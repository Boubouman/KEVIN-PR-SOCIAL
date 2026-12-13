import os
import json
import hmac
from pathlib import Path
from threading import Lock
from datetime import datetime, timezone

import requests
from flask import Flask, jsonify, request, Response


app = Flask(__name__)
LOCAL_AUTH_TOKEN = ""

@app.before_request
def authentifier_requete_locale():
    expected = LOCAL_AUTH_TOKEN
    provided = request.headers.get("Authorization", "")
    expected_header = "Bearer " + expected if expected else ""
    if not expected_header or not hmac.compare_digest(provided, expected_header):
        return jsonify({"ok": False, "error": "unauthorized"}), 401


API_BASE = os.getenv(
    "PRSOCIAL_API_BASE",
    "https://api.pr.social/api/v1"
).rstrip("/")

API_TOKEN = os.getenv("PRSOCIAL_API_TOKEN", "")
ACCOUNT_IDENTITY = os.getenv(
    "PRSOCIAL_ACCOUNT_IDENTITY",
    "kara.bed"
)

work_enabled = False
active_order = None
service_cursor = 0
state_lock = Lock()
order_request_in_progress = False

HTML_FILE = None

STATE_FILE = Path(os.environ.get(
    "KEVIN_PR_SOCIAL_STATE_DIR",
    str(Path.home())
)) / ".worker_state.json"

REWARDS_FILE = STATE_FILE.with_name(".confirmed_rewards.json")


def save_confirmed_reward(order, reward):
    """Enregistre une récompense confirmée sans écraser un registre illisible."""
    import math

    order_id = str(order.get("order_id") or "").strip()
    if not order_id:
        return False

    try:
        amount = float(reward or 0)
        if not math.isfinite(amount) or amount < 0:
            return False
    except (TypeError, ValueError):
        return False

    with state_lock:
        try:
            data = json.loads(REWARDS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {"records": []}
        except (OSError, ValueError):
            return False

        if not isinstance(data, dict):
            return False

        records = data.get("records")
        if not isinstance(records, list):
            return False

        if any(
            isinstance(item, dict)
            and str(item.get("order_id")) == order_id
            for item in records
        ):
            return True

        records.append({
            "order_id": order_id,
            "action": order.get("action", ""),
            "account": order.get("account_identity", ""),
            "reward": amount,
            "date": datetime.now(timezone.utc).isoformat()
        })

        temporary_file = REWARDS_FILE.with_name(
            ".confirmed_rewards.json.tmp"
        )

        try:
            temporary_file.write_text(
                json.dumps({"records": records}, ensure_ascii=False),
                encoding="utf-8"
            )
            temporary_file.replace(REWARDS_FILE)
            return True
        except OSError:
            return False


def configure_android(data_dir, api_token, account_identity="kara.bed",
                     api_base="https://api.pr.social/api/v1", html_path=None,
                     local_auth_token=None):
    """Configuration transmise par l'application Android au démarrage."""
    global STATE_FILE, REWARDS_FILE, API_TOKEN, ACCOUNT_IDENTITY, API_BASE, HTML_FILE, LOCAL_AUTH_TOKEN
    private_dir = Path(data_dir)
    private_dir.mkdir(parents=True, exist_ok=True)
    STATE_FILE = private_dir / ".worker_state.json"
    REWARDS_FILE = private_dir / ".confirmed_rewards.json"
    API_TOKEN = api_token or ""
    ACCOUNT_IDENTITY = account_identity or "kara.bed"
    API_BASE = (api_base or "https://api.pr.social/api/v1").rstrip("/")
    HTML_FILE = Path(html_path) if html_path else None
    LOCAL_AUTH_TOKEN = local_auth_token or ""
    restore_worker_state()
    return True


def save_worker_state():
    state = {
        "work_enabled": work_enabled,
        "active_order": active_order,
        "service_cursor": service_cursor
    }
    temporary_file = STATE_FILE.with_name(".worker_state.json.tmp")
    try:
        temporary_file.write_text(
            json.dumps(state, ensure_ascii=False),
            encoding="utf-8"
        )
        temporary_file.replace(STATE_FILE)
        return True
    except OSError:
        return False


def restore_worker_state():
    global work_enabled, active_order, service_cursor

    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return

        work_enabled = False  # Redémarrage : reprise uniquement après action manuelle

        order = state.get("active_order")
        if isinstance(order, dict) and order.get("order_id") and order.get("url"):
            active_order = order

        service_cursor = max(0, int(state.get("service_cursor", 0)))
    except (OSError, ValueError, TypeError):
        pass


restore_worker_state()


def set_api_token(api_token):
    global API_TOKEN
    API_TOKEN = (api_token or "").strip()
    return bool(API_TOKEN)


def api_get(endpoint, params=None):
    if not API_TOKEN:
        return None, {"error": "api_token_not_configured"}, 503

    query = {"api_token": API_TOKEN}
    if params:
        query.update(params)

    try:
        response = requests.get(
            f"{API_BASE}/{endpoint}",
            params=query,
            timeout=20
        )
        try:
            data = response.json()
        except ValueError:
            return None, {"error": "invalid_api_response"}, 502

        if not isinstance(data, dict):
            return None, {"error": "invalid_api_response"}, 502

        return data, None, response.status_code

    except requests.RequestException:
        return None, {"error": "prsocial_connection_failed"}, 502


@app.get("/")
def home():
    page = HTML_FILE or (
        Path(__file__).resolve().parent.parent / "app" / "index.html"
    )
    if not page.is_file():
        return jsonify({"ok": False, "error": "interface_not_found"}), 500
    if not LOCAL_AUTH_TOKEN:
        return jsonify({"ok": False, "error": "local_auth_not_configured"}), 503

    content = page.read_text(encoding="utf-8")
    content = content.replace(
        "__KEVIN_LOCAL_AUTH_PLACEHOLDER__",
        json.dumps(LOCAL_AUTH_TOKEN)
    )
    response = Response(content, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "authenticated": True,
        "service": "KEVIN PR SOCIAL Backend"
    })


@app.get("/api/services")
def services():
    data, error, status = api_get("services")
    if error:
        return jsonify({"ok": False, **error}), status

    return jsonify({
        "ok": status < 400 and not data.get("error"),
        "status": status,
        "data": data
    }), status if status >= 400 else 200


@app.get("/api/accounts")
def accounts():
    try:
        page = int(request.args.get("page", 1))
        limit = int(request.args.get("limit", 100))
    except (TypeError, ValueError):
        return jsonify({
            "ok": False,
            "error": "invalid_page_or_limit"
        }), 400

    if page < 1 or limit < 1:
        return jsonify({
            "ok": False,
            "error": "page_and_limit_must_be_positive"
        }), 400

    limit = min(limit, 500)

    data, error, status = api_get("accounts", {
        "platform": "instagram",
        "page": page,
        "limit": limit
    })

    if error:
        return jsonify({"ok": False, **error}), status

    return jsonify({
        "ok": status < 400 and not data.get("error"),
        "status": status,
        "data": data
    }), status if status >= 400 else 200



@app.post("/api/accounts/add")
def add_accounts():
    if not API_TOKEN:
        return jsonify({"ok": False, "error": "api_token_not_configured"}), 503

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_json_body"}), 400

    usernames = body.get("usernames")
    if isinstance(usernames, str):
        usernames = usernames.replace(",", "\\n").splitlines()

    if not isinstance(usernames, list):
        return jsonify({"ok": False, "error": "usernames_must_be_a_list"}), 400

    cleaned = []
    for username in usernames:
        if not isinstance(username, str):
            continue
        name = username.strip().lstrip("@")
        if name and name not in cleaned:
            cleaned.append(name)

    if not cleaned:
        return jsonify({"ok": False, "error": "no_valid_usernames"}), 400

    if len(cleaned) > 1000:
        return jsonify({"ok": False, "error": "maximum_1000_usernames_per_request"}), 400

    try:
        response = requests.post(
            f"{API_BASE}/accounts/add",
            params={"api_token": API_TOKEN},
            json={"platform": "instagram", "usernames": cleaned},
            timeout=30
        )
        try:
            data = response.json()
        except ValueError:
            return jsonify({"ok": False, "error": "invalid_api_response"}), 502

        if not isinstance(data, dict):
            return jsonify({"ok": False, "error": "invalid_api_response"}), 502

        return jsonify({
            "ok": response.status_code < 400 and not data.get("error"),
            "status": response.status_code,
            "data": data
        }), response.status_code if response.status_code >= 400 else 200

    except requests.RequestException:
        return jsonify({"ok": False, "error": "prsocial_connection_failed"}), 502

@app.get("/api/accounts/confirm")
def confirm_account():
    # Sans usernames : PR.SOCIAL examine tous les comptes
    # Instagram associés qui nécessitent une confirmation.
    data, error, status = api_get("accounts/confirm")

    if error:
        return jsonify({"ok": False, **error}), status

    return jsonify({
        "ok": status < 400 and not data.get("error"),
        "status": status,
        "data": data
    }), status if status >= 400 else 200


@app.get("/api/rewards")
def get_rewards():
    """Retourne le registre local des récompenses confirmées."""
    with state_lock:
        try:
            data = json.loads(REWARDS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {"records": []}
        except (OSError, ValueError):
            return jsonify({
                "ok": False,
                "error": "rewards_registry_unreadable"
            }), 500

        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            return jsonify({
                "ok": False,
                "error": "rewards_registry_invalid"
            }), 500

        records = [
            item for item in data["records"]
            if isinstance(item, dict)
        ]

    return jsonify({
        "ok": True,
        "records": records
    })


@app.get("/api/diagnostics")
def diagnostics():
    """Diagnostic local en lecture seule, sans données secrètes."""
    with state_lock:
        try:
            data = json.loads(REWARDS_FILE.read_text(encoding="utf-8"))
            records = data.get("records") if isinstance(data, dict) else None
            if not isinstance(records, list):
                raise ValueError("invalid_registry")
            records = [r for r in records if isinstance(r, dict)]
            valid = [
                r for r in records
                if r.get("action") in ("like", "follow")
                and str(r.get("order_id") or "").strip()
            ]
            total = sum(
                float(r.get("reward", 0) or 0)
                for r in valid
            )
            return jsonify({
                "ok": True,
                "registry": "available",
                "total_records": len(valid),
                "likes": sum(r["action"] == "like" for r in valid),
                "follows": sum(r["action"] == "follow" for r in valid),
                "earned": round(total, 8),
                "active_order": active_order is not None,
                "worker_enabled": work_enabled
            })
        except FileNotFoundError:
            return jsonify({
                "ok": True,
                "registry": "not_created",
                "total_records": 0,
                "likes": 0,
                "follows": 0,
                "earned": 0,
                "active_order": active_order is not None,
                "worker_enabled": work_enabled
            })
        except (OSError, ValueError, TypeError):
            return jsonify({
                "ok": False,
                "registry": "unreadable_or_invalid"
            }), 500


@app.post("/api/work/start")
def start_work():
    global work_enabled
    with state_lock:
        work_enabled = True
        saved = save_worker_state()
    return jsonify({
        "ok": True,
        "enabled": True,
        "saved": saved
    })


@app.post("/api/work/stop")
def stop_work():
    global work_enabled
    with state_lock:
        work_enabled = False
        saved = save_worker_state()
        order_kept = active_order is not None
    return jsonify({
        "ok": True,
        "enabled": False,
        "active_order_kept": order_kept,
        "saved": saved
    })


@app.get("/api/work/status")
def work_status():
    return jsonify({
        "ok": True,
        "enabled": work_enabled,
        "active_order": active_order,
        "account_identity": ACCOUNT_IDENTITY
    })


@app.post("/api/work/next")
def next_order():
    global active_order, service_cursor, order_request_in_progress

    with state_lock:
        if not work_enabled:
            return jsonify({"ok": False, "error": "work_stopped"}), 409

        if active_order:
            return jsonify({"ok": True, "existing": True, "order": active_order})

        if order_request_in_progress:
            return jsonify({"ok": False, "error": "order_request_in_progress"}), 409

        order_request_in_progress = True

    try:
        data, error, status = api_get("services")
        if error:
            return jsonify({"ok": False, **error}), status

        available_services = [
            service for service in data.get("services", [])
            if service.get("platform") == "instagram"
            and service.get("action") in ("like", "follow")
            and int(service.get("available", 0) or 0) > 0
            and service.get("service_id") is not None
        ]

        if not available_services:
            return jsonify({
                "ok": False,
                "error": "no_instagram_tasks_available"
            }), 404

        available_services.sort(
            key=lambda service: (
                service["action"] != "like",
                int(service["service_id"])
            )
        )

        with state_lock:
            selected = available_services[
                service_cursor % len(available_services)
            ]
            service_cursor += 1

        result, error, status = api_get("getOrder", {
            "service_id": int(selected["service_id"]),
            "account_identity": ACCOUNT_IDENTITY
        })

        if error:
            return jsonify({"ok": False, **error}), status

        order_data = result.get("response")
        if not isinstance(order_data, dict):
            api_error = result.get("error", "invalid_order_response")

            if api_error == "empty":
                retry_after = result.get("retry_after", 0)
                try:
                    retry_after = max(0, int(retry_after or 0))
                except (TypeError, ValueError):
                    retry_after = 0

                return jsonify({
                    "ok": False,
                    "error": (
                        "Aucune tâche disponible pour ce service."
                        + (
                            f" Réessaie dans {retry_after} secondes."
                            if retry_after else ""
                        )
                    ),
                    "code": "empty",
                    "retry_after": retry_after
                }), 409

            return jsonify({
                "ok": False,
                "error": str(api_error)
            }), 409

        if not order_data.get("id") or not order_data.get("url"):
            return jsonify({"ok": False, "error": "incomplete_order_response"}), 502

        new_order = {
            "order_id": order_data["id"],
            "url": order_data["url"],
            "service_id": order_data.get("service_id", selected["service_id"]),
            "action": order_data.get("action", selected["action"]),
            "reward": order_data.get("reward", 0),
            "retry_after": order_data.get("retry_after", 0),
            "account_identity": ACCOUNT_IDENTITY
        }

        with state_lock:
            active_order = new_order
            continue_work = work_enabled
            saved = save_worker_state()

        if not saved:
            return jsonify({
                "ok": False,
                "error": "order_state_save_failed",
                "order": new_order
            }), 500

        if not continue_work:
            ignored, ignore_error, ignore_status = api_get("ignore", {
                "order_id": new_order["order_id"],
                "account_identity": new_order["account_identity"]
            })

            if not ignore_error and ignored.get("ok") is True:
                with state_lock:
                    if active_order and active_order["order_id"] == new_order["order_id"]:
                        active_order = None
                        save_worker_state()

                return jsonify({
                    "ok": False,
                    "error": "work_stopped_order_released"
                }), 409

            return jsonify({
                "ok": False,
                "error": "work_stopped_order_kept",
                "order": new_order
            }), 409

        return jsonify({
            "ok": True,
            "existing": False,
            "order": new_order
        })

    finally:
        with state_lock:
            order_request_in_progress = False


@app.post("/api/work/check")
def check_order():
    global active_order

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({
            "ok": False,
            "error": "no_active_order"
        }), 404

    result, error, status = api_get("check", {
        "order_id": order["order_id"],
        "account_identity": order["account_identity"]
    })

    if error:
        return jsonify({"ok": False, **error}), status

    if result.get("ok") is True:
        if result.get("status") == "on_check":
            return jsonify({
                "ok": True,
                "completed": False,
                "pending": True,
                "message": "Vérification Instagram en attente.",
                "order": order,
                "api": result
            })

        reward = result.get("reward", 0)

        # La récompense doit être enregistrée avant de supprimer la tâche.
        if not save_confirmed_reward(order, reward):
            return jsonify({
                "ok": False,
                "completed": False,
                "error": "reward_save_failed",
                "message": "Impossible d'enregistrer la récompense. La tâche est conservée."
            }), 500

        with state_lock:
            if not active_order or active_order.get("order_id") != order["order_id"]:
                return jsonify({
                    "ok": False,
                    "completed": False,
                    "error": "active_order_changed",
                    "message": "La tâche active a changé. Le registre de récompenses a été conservé."
                }), 409

            previous_order = active_order
            active_order = None

            if not save_worker_state():
                active_order = previous_order
                return jsonify({
                    "ok": False,
                    "completed": False,
                    "error": "worker_state_save_failed",
                    "message": "La récompense est enregistrée, mais la tâche n'a pas pu être clôturée."
                }), 500

        return jsonify({
            "ok": True,
            "completed": True,
            "pending": False,
            "order_id": order["order_id"],
            "reward": reward,
            "message": "Tâche confirmée et récompense enregistrée."
        })

    api_error = result.get("error", "check_not_confirmed")

    if api_error in ("order_not_taken", "account_not_linked",
                     "account_identity_invalid"):
        with state_lock:
            if active_order and active_order.get("order_id") == order["order_id"]:
                previous_order = active_order
                active_order = None
                if not save_worker_state():
                    active_order = previous_order

    return jsonify({
        "ok": False,
        "completed": False,
        "error": api_error,
        "message": "La tâche n'est pas encore confirmée.",
        "api": result
    }), 409


@app.post("/api/work/ignore")
def ignore_order():
    global active_order

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({
            "ok": False,
            "error": "no_active_order"
        }), 404

    result, error, status = api_get("ignore", {
        "order_id": order["order_id"],
        "account_identity": order["account_identity"]
    })

    if error:
        return jsonify({"ok": False, **error}), status

    if result.get("ok") is True:
        with state_lock:
            if active_order and active_order["order_id"] == order["order_id"]:
                active_order = None
                save_worker_state()
        return jsonify({"ok": True, "released": True})

    return jsonify({
        "ok": False,
        "error": result.get("error", "ignore_failed")
    }), 409


def start_server():
    """Point d'entrée appelé depuis Android/Chaquopy."""
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False,
        use_reloader=False,
        threaded=True
    )


if __name__ == "__main__":
    start_server()
