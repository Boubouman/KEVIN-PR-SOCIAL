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
# Identité Android strictement verrouillée.
ACCOUNT_IDENTITY = ""

work_enabled = False
active_order = None
reservation_recovery = None
service_cursor = 0
state_lock = Lock()
check_lock = Lock()
order_request_in_progress = False

def normalized_order_account(order):
    if not isinstance(order, dict):
        return ""
    return str(
        order.get("account_identity") or order.get("account") or ""
    ).strip().lstrip("@").lower()


def order_matches_configured_account(order):
    configured = str(ACCOUNT_IDENTITY or "").strip().lstrip("@").lower()
    return bool(configured and normalized_order_account(order) == configured)


HTML_FILE = None

STATE_FILE = Path(os.environ.get(
    "KEVIN_PR_SOCIAL_STATE_DIR",
    str(Path.home())
)) / ".worker_state.json"

REWARDS_FILE = STATE_FILE.with_name(".confirmed_rewards.json")


DIAGNOSTICS_FILE = STATE_FILE.with_name(".prsocial_diagnostics.json")


def save_prsocial_diagnostic(event, details):
    """Journal local limité aux diagnostics techniques non secrets."""
    allowed = {
        "service_id", "order_id", "account_identity", "http_status",
        "api_ok", "api_error", "response_is_dict",
        "returned_account", "returned_service_id",
        "status", "pending", "retry_after", "error"
    }
    record = {
        "time": datetime.now(timezone.utc).isoformat(),
        "event": str(event)[:40],
        "details": {
            key: value for key, value in details.items()
            if key in allowed
        }
    }

    with state_lock:
        try:
            try:
                data = json.loads(DIAGNOSTICS_FILE.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = []
            if not isinstance(data, list):
                data = []
            data.append(record)
            temporary = DIAGNOSTICS_FILE.with_name(
                ".prsocial_diagnostics.json.tmp"
            )
            temporary.write_text(
                json.dumps(data[-100:], ensure_ascii=False),
                encoding="utf-8"
            )
            temporary.replace(DIAGNOSTICS_FILE)
            return True
        except (OSError, ValueError, TypeError):
            return False


def save_confirmed_reward(order, reward):
    """Enregistre une récompense par commande et compte sans perdre l'historique."""
    import math

    order_id = str(order.get("order_id") or "").strip()
    account = str(
        order.get("account_identity")
        or order.get("account")
        or ACCOUNT_IDENTITY
        or ""
    ).strip().lstrip("@").lower()

    if not order_id or not account:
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

        for item in records:
            if not isinstance(item, dict):
                continue
            if str(item.get("order_id") or "").strip() != order_id:
                continue

            existing_account = str(item.get("account") or "").strip().lstrip("@").lower()

            # Les anciennes entrées sans compte restent protégées contre les doublons.
            if not existing_account or existing_account == account:
                return True
            return False

        records.append({
            "order_id": order_id,
            "action": order.get("action", "follow"),
            "account": account,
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


def configure_android(data_dir, api_token, account_identity="",
                     api_base="https://api.pr.social/api/v1", html_path=None,
                     local_auth_token=None):
    """Configuration transmise par l'application Android au démarrage."""
    global STATE_FILE, REWARDS_FILE, DIAGNOSTICS_FILE, API_TOKEN, ACCOUNT_IDENTITY, API_BASE, HTML_FILE, LOCAL_AUTH_TOKEN
    private_dir = Path(data_dir)
    private_dir.mkdir(parents=True, exist_ok=True)
    STATE_FILE = private_dir / ".worker_state.json"
    REWARDS_FILE = private_dir / ".confirmed_rewards.json"
    DIAGNOSTICS_FILE = private_dir / ".prsocial_diagnostics.json"
    API_TOKEN = api_token or ""
    ACCOUNT_IDENTITY = str(account_identity or "").strip().lstrip("@").lower()
    API_BASE = (api_base or "https://api.pr.social/api/v1").rstrip("/")
    HTML_FILE = Path(html_path) if html_path else None
    LOCAL_AUTH_TOKEN = local_auth_token or ""
    restore_worker_state()
    return True


def save_worker_state():
    state = {
        "work_enabled": work_enabled,
        "active_order": active_order,
        "reservation_recovery": reservation_recovery,
        "service_cursor": service_cursor,
        "account_identity": ACCOUNT_IDENTITY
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
    global work_enabled, active_order, reservation_recovery, service_cursor, ACCOUNT_IDENTITY

    try:
        raw_state = STATE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        # Installation neuve : aucun état antérieur.
        return
    except OSError:
        reservation_recovery = {
            "action": "unknown",
            "service_id": None,
            "account_identity": ACCOUNT_IDENTITY,
            "status": "state_file_unreadable"
        }
        work_enabled = False
        return

    try:
        state = json.loads(raw_state)
        if not isinstance(state, dict):
            raise ValueError("invalid_state_structure")

        work_enabled = False

        saved_account = str(state.get("account_identity") or "").strip().lstrip("@").lower()
        if saved_account:
            ACCOUNT_IDENTITY = saved_account

        order = state.get("active_order")
        if order is not None:
            if (
                not isinstance(order, dict)
                or not order.get("order_id")
                or not order.get("url")
                or not normalized_order_account(order)
            ):
                raise ValueError("invalid_active_order")
            active_order = order

        recovery = state.get("reservation_recovery")
        if recovery is not None:
            if not isinstance(recovery, dict) or not recovery.get("account_identity"):
                raise ValueError("invalid_recovery_marker")
            reservation_recovery = dict(recovery)
            reservation_recovery["status"] = "reconciliation_required"
            work_enabled = False

        cursor = int(state.get("service_cursor", 0))
        if cursor < 0:
            raise ValueError("invalid_service_cursor")
        service_cursor = cursor

    except (ValueError, TypeError):
        reservation_recovery = {
            "action": "unknown",
            "service_id": None,
            "account_identity": ACCOUNT_IDENTITY,
            "status": "state_file_invalid"
        }
        work_enabled = False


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



def api_post(endpoint, payload=None, params=None):
    """Envoie une requête POST JSON à l'API officielle PR.SOCIAL."""
    if not API_TOKEN:
        return None, {"error": "api_token_not_configured"}, 503

    query = {"api_token": API_TOKEN}
    if params:
        query.update(params)

    try:
        response = requests.post(
            f"{API_BASE}/{endpoint}",
            params=query,
            json=payload or {},
            timeout=30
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





def _collect_instagram_usernames(value):
    found = set()
    if isinstance(value, dict):
        for key in ("username", "account_identity", "identity"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                found.add(item.strip().lstrip("@").lower())
        for child in value.values():
            found.update(_collect_instagram_usernames(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_collect_instagram_usernames(child))
    return found


@app.post("/api/accounts/select")
def select_account():
    global ACCOUNT_IDENTITY, order_request_in_progress

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_json_body"}), 400

    username = str(body.get("username") or "").strip().lstrip("@").lower()
    if not username:
        return jsonify({"ok": False, "error": "invalid_account_identity"}), 400
    if not API_TOKEN:
        return jsonify({"ok": False, "error": "api_token_not_configured"}), 503

    with state_lock:
        if active_order:
            return jsonify({"ok": False, "error": "active_order_must_be_released_first"}), 409
        if work_enabled:
            return jsonify({"ok": False, "error": "stop_worker_before_account_switch"}), 409
        if order_request_in_progress:
            return jsonify({"ok": False, "error": "order_request_in_progress"}), 409
        order_request_in_progress = True
        previous_account = ACCOUNT_IDENTITY

    try:
        found = False
        page = 1
        while page <= 100:
            data, error, status = api_get("accounts", {
                "platform": "instagram", "page": page, "limit": 500
            })
            if error:
                return jsonify({"ok": False, **error}), status
            if not isinstance(data, dict) or data.get("error"):
                return jsonify({
                    "ok": False,
                    "error": data.get("error", "invalid_accounts_response")
                    if isinstance(data, dict) else "invalid_accounts_response"
                }), 502

            found = username in _collect_instagram_usernames(data)
            if found:
                break

            pagination = data.get("pagination") or data.get("meta") or {}
            total_pages = (
                pagination.get("total_pages")
                or pagination.get("last_page")
                or data.get("total_pages")
            ) if isinstance(pagination, dict) else data.get("total_pages")

            if total_pages is not None:
                try:
                    if page >= int(total_pages):
                        break
                except (TypeError, ValueError):
                    break
            else:
                accounts_data = data.get("accounts")
                if isinstance(accounts_data, list) and len(accounts_data) < 500:
                    break
                if not isinstance(accounts_data, list):
                    break
            page += 1

        if not found:
            return jsonify({"ok": False, "error": "instagram_account_not_found"}), 404

        with state_lock:
            if active_order or work_enabled:
                return jsonify({"ok": False, "error": "account_switch_blocked"}), 409
            ACCOUNT_IDENTITY = username
            if not save_worker_state():
                ACCOUNT_IDENTITY = previous_account
                return jsonify({"ok": False, "error": "worker_state_save_failed"}), 500

        return jsonify({"ok": True, "account_identity": username})
    finally:
        with state_lock:
            order_request_in_progress = False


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
    # Ne confirmer que le compte Instagram configuré.
    data, error, status = api_get("accounts/confirm", {
        "usernames": ACCOUNT_IDENTITY,
        "post": "1"
    })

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
            registry = {
                "registry": "available",
                "total_records": len(valid),
                "likes": sum(r["action"] == "like" for r in valid),
                "follows": sum(r["action"] == "follow" for r in valid),
                "earned": round(total, 8)
            }
        except FileNotFoundError:
            registry = {
                "registry": "not_created",
                "total_records": 0,
                "likes": 0,
                "follows": 0,
                "earned": 0
            }
        except (OSError, ValueError, TypeError):
            return jsonify({
                "ok": False,
                "registry": "unreadable_or_invalid"
            }), 500

        try:
            diagnostic_events = json.loads(
                DIAGNOSTICS_FILE.read_text(encoding="utf-8")
            )
            if not isinstance(diagnostic_events, list):
                diagnostic_events = []
        except (FileNotFoundError, OSError, ValueError):
            diagnostic_events = []

        diagnostic_events = [
            event for event in diagnostic_events
            if isinstance(event, dict)
        ][-100:]

        return jsonify({
            "ok": True,
            **registry,
            "diagnostic_events": diagnostic_events,
            "active_order": active_order is not None,
            "worker_enabled": work_enabled
        })


@app.post("/api/work/start")
def start_work():
    global work_enabled

    with state_lock:
        if not ACCOUNT_IDENTITY:
            return jsonify({"ok": False, "error": "account_not_selected"}), 409
        if order_request_in_progress:
            return jsonify({"ok": False, "error": "order_request_in_progress"}), 409
        if active_order and not order_matches_configured_account(active_order):
            return jsonify({
                "ok": False,
                "error": "active_order_account_mismatch",
                "requires_release": True
            }), 409

        previous_enabled = work_enabled
        work_enabled = True

        if not save_worker_state():
            work_enabled = previous_enabled
            return jsonify({
                "ok": False,
                "error": "worker_state_save_failed"
            }), 500

    return jsonify({
        "ok": True,
        "enabled": True,
        "saved": True
    })


@app.post("/api/work/stop")
def stop_work():
    global work_enabled
    with state_lock:
        work_enabled = False
        saved = save_worker_state()
        order_kept = active_order is not None
        request_running = order_request_in_progress

    pause_confirmed = saved and not order_kept and not request_running

    if request_running:
        state_label = "ARRÊT EN COURS"
    elif order_kept:
        state_label = "TÂCHE EN ATTENTE"
    elif pause_confirmed:
        state_label = "PAUSE LOCALE"
    else:
        state_label = "PAUSE NON CONFIRMÉE"

    return jsonify({
        "ok": True,
        "enabled": False,
        "active_order_kept": order_kept,
        "request_in_progress": request_running,
        "pause_confirmed": pause_confirmed,
        "state_label": state_label,
        "saved": saved
    })


@app.get("/api/work/status")
def work_status():
    with state_lock:
        order = dict(active_order) if active_order else None
        enabled = work_enabled
        request_running = order_request_in_progress
        recovery = dict(reservation_recovery) if reservation_recovery else None

    matches = order_matches_configured_account(order) if order else True
    pause_confirmed = not enabled and not order and not request_running

    if recovery:
        state_label = "RESERVATION A RECONCILIER"
    elif enabled:
        state_label = "TRAVAIL ACTIF"
    elif request_running:
        state_label = "ARRÊT EN COURS"
    elif order:
        state_label = "TÂCHE EN ATTENTE"
    else:
        state_label = "PAUSE LOCALE"

    return jsonify({
        "ok": True,
        "enabled": enabled,
        "active_order": order,
        "reservation_recovery": recovery,
        "account_identity": ACCOUNT_IDENTITY,
        "active_order_account_matches": matches,
        "active_order_requires_release": bool(order and not matches),
        "request_in_progress": request_running,
        "pause_confirmed": pause_confirmed,
        "state_label": state_label,
        "verification_status": (
            "a_verifier_aupres_de_pr_social" if order else "aucune_tache_locale"
        )
    })


@app.post("/api/work/next")
def next_order():
    global active_order, reservation_recovery, service_cursor, order_request_in_progress

    with state_lock:
        if not ACCOUNT_IDENTITY:
            return jsonify({"ok": False, "error": "account_not_selected"}), 409
        if not work_enabled:
            return jsonify({"ok": False, "error": "work_stopped"}), 409
        if active_order:
            if not order_matches_configured_account(active_order):
                return jsonify({
                    "ok": False,
                    "error": "active_order_account_mismatch",
                    "requires_release": True
                }), 409
            return jsonify({
                "ok": True,
                "existing": True,
                "order": active_order
            })
        if order_request_in_progress:
            return jsonify({
                "ok": False,
                "error": "order_request_in_progress"
            }), 409
        order_request_in_progress = True

    try:
        data, error, status = api_get("services")
        if error:
            return jsonify({"ok": False, **error}), status
        if not isinstance(data, dict) or data.get("error"):
            return jsonify({
                "ok": False,
                "error": data.get("error", "invalid_services_response")
                if isinstance(data, dict) else "invalid_services_response"
            }), 502

        available_services = []

        for service in data.get("services", []):
            if not isinstance(service, dict):
                continue
            if service.get("platform") != "instagram":
                continue
            if service.get("action") != "follow":
                continue

            try:
                available = int(service.get("available", 0) or 0)
                service_id = int(service.get("service_id"))
            except (TypeError, ValueError):
                continue

            if available > 0 and service_id > 0:
                available_services.append({
                    **service,
                    "service_id": service_id
                })

        if not available_services:
            return jsonify({
                "ok": False,
                "error": "no_instagram_tasks_available",
                "retry_after": 60
            }), 404

        available_services.sort(key=lambda item: item["service_id"])

        with state_lock:
            selected = available_services[
                service_cursor % len(available_services)
            ]
            service_cursor += 1

        with state_lock:
            recovery_marker = {
                "action": "follow",
                "service_id": int(selected["service_id"]),
                "account_identity": ACCOUNT_IDENTITY,
                "status": "reservation_request_started"
            }
            reservation_recovery = recovery_marker
            if not save_worker_state():
                reservation_recovery = None
                return jsonify({
                    "ok": False,
                    "error": "reservation_intent_save_failed"
                }), 500

        app.logger.warning(
            "PRSOCIAL_ORDER_REQUEST %s",
            json.dumps({
                "service_id": int(selected["service_id"]),
                "account_identity": ACCOUNT_IDENTITY
            }, ensure_ascii=False)
        )
        save_prsocial_diagnostic("ORDER_REQUEST", {
            "service_id": int(selected["service_id"]),
            "account_identity": ACCOUNT_IDENTITY
        })

        result, error, status = api_get("getOrder", {
            "service_id": int(selected["service_id"]),
            "account_identity": ACCOUNT_IDENTITY
        })

        if error:
            save_prsocial_diagnostic("ORDER_TRANSPORT_ERROR", {
                "service_id": int(selected["service_id"]),
                "account_identity": ACCOUNT_IDENTITY,
                "http_status": status,
                "error": error.get("error") if isinstance(error, dict) else str(error)
            })
            return jsonify({"ok": False, **error}), status

        if not isinstance(result, dict):
            return jsonify({
                "ok": False,
                "error": "invalid_order_response"
            }), 502

        order_data = result.get("response")

        app.logger.warning(
            "PRSOCIAL_ORDER_RESULT %s",
            json.dumps({
                "http_status": status,
                "api_ok": result.get("ok"),
                "api_error": result.get("error"),
                "response_is_dict": isinstance(order_data, dict),
                "order_id": order_data.get("id") if isinstance(order_data, dict) else None,
                "returned_account": (
                    order_data.get("account_identity") or order_data.get("account")
                    if isinstance(order_data, dict) else None
                ),
                "returned_service_id": (
                    order_data.get("service_id") if isinstance(order_data, dict) else None
                )
            }, ensure_ascii=False)
        )
        save_prsocial_diagnostic("ORDER_RESULT", {
            "http_status": status,
            "api_ok": result.get("ok"),
            "api_error": result.get("error"),
            "response_is_dict": isinstance(order_data, dict),
            "order_id": order_data.get("id") if isinstance(order_data, dict) else None,
            "returned_account": (
                order_data.get("account_identity") or order_data.get("account")
                if isinstance(order_data, dict) else None
            ),
            "returned_service_id": (
                order_data.get("service_id") if isinstance(order_data, dict) else None
            )
        })


        if not isinstance(order_data, dict):
            api_error = result.get("error", "invalid_order_response")
            retry_after = result.get("retry_after", 0)

            try:
                retry_after = max(0, int(retry_after or 0))
            except (TypeError, ValueError):
                retry_after = 0

            return jsonify({
                "ok": False,
                "error": api_error,
                "retry_after": retry_after,
                "api": result
            }), 409

        returned_account = (
            order_data.get("account_identity")
            or order_data.get("account")
            or ACCOUNT_IDENTITY
        )

        normalized_returned = str(returned_account or "").strip().lstrip("@").lower()
        normalized_configured = str(ACCOUNT_IDENTITY or "").strip().lstrip("@").lower()

        if not normalized_configured:
            return jsonify({
                "ok": False,
                "error": "reserved_order_account_missing",
                "reconciliation_required": True
            }), 409

        if normalized_returned != normalized_configured:
            return jsonify({
                "ok": False,
                "error": "reserved_order_account_mismatch",
                "message": "Le compte retourné ne correspond pas au compte sélectionné.",
                "reconciliation_required": True
            }), 409

        try:
            order_id = int(order_data.get("id"))
        except (TypeError, ValueError):
            return jsonify({
                "ok": False,
                "error": "invalid_order_id"
            }), 502

        url = str(order_data.get("url") or "").strip()

        if not url:
            return jsonify({
                "ok": False,
                "error": "incomplete_order_response"
            }), 502

        try:
            reward = float(
                order_data.get("reward", selected.get("reward", 0)) or 0
            )
            if reward < 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({
                "ok": False,
                "error": "invalid_order_reward"
            }), 502

        try:
            api_retry_after = max(
                0, int(order_data.get("retry_after") or 0)
            )
        except (TypeError, ValueError):
            api_retry_after = 0

        try:
            service_delay = max(
                0, int(selected.get("delay") or 0)
            )
        except (TypeError, ValueError):
            service_delay = 0

        retry_after = max(api_retry_after, service_delay)

        new_order = {
            "order_id": order_id,
            "url": url,
            "service_id": order_data.get(
                "service_id", selected["service_id"]
            ),
            "action": selected.get("action"),
            "reward": reward,
            "retry_after": retry_after,
            "reserved_at": datetime.now(timezone.utc).timestamp(),
            "account_identity": ACCOUNT_IDENTITY,
            "account": ACCOUNT_IDENTITY
        }

        with state_lock:
            active_order = new_order
            continue_work = work_enabled
            reservation_recovery = None
            saved = save_worker_state()
            if not saved:
                reservation_recovery = recovery_marker

        if not saved:
            return jsonify({
                "ok": False,
                "error": "order_state_save_failed",
                "order": new_order,
                "reconciliation_required": True
            }), 500

        if not continue_work:
            return jsonify({
                "ok": False,
                "error": "work_stopped_order_kept",
                "message": "Le travail a été arrêté. La tâche reste réservée jusqu’à sa libération manuelle.",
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


@app.post("/api/work/like/next")
def next_like_order():
    global active_order, reservation_recovery, order_request_in_progress

    with state_lock:
        if not ACCOUNT_IDENTITY:
            return jsonify({"ok": False, "error": "account_not_selected"}), 409
        if work_enabled:
            return jsonify({"ok": False, "error": "stop_worker_before_manual_like"}), 409
        if active_order:
            return jsonify({
                "ok": False,
                "error": "active_order_must_be_released_or_checked",
                "order": active_order
            }), 409
        if order_request_in_progress:
            return jsonify({"ok": False, "error": "order_request_in_progress"}), 409
        order_request_in_progress = True
        selected_account = ACCOUNT_IDENTITY

    try:
        data, error, status = api_get("services")
        if error:
            return jsonify({"ok": False, **error}), status
        if not isinstance(data, dict) or data.get("error"):
            return jsonify({
                "ok": False,
                "error": data.get("error", "invalid_services_response")
                if isinstance(data, dict) else "invalid_services_response"
            }), 502

        available_services = []
        for service in data.get("services", []):
            if not isinstance(service, dict):
                continue
            if str(service.get("platform", "")).lower() != "instagram":
                continue
            if str(service.get("action", "")).lower() != "like":
                continue
            try:
                available = int(service.get("available", 0) or 0)
                service_id = int(service.get("service_id"))
            except (TypeError, ValueError):
                continue
            if available > 0 and service_id > 0:
                available_services.append({**service, "service_id": service_id})

        if not available_services:
            return jsonify({"ok": False, "error": "no_instagram_like_tasks_available"}), 404

        available_services.sort(key=lambda item: item["service_id"])
        selected = available_services[0]

        with state_lock:
            recovery_marker = {
                "action": "like",
                "service_id": selected["service_id"],
                "account_identity": selected_account,
                "status": "reservation_request_started"
            }
            reservation_recovery = recovery_marker
            if not save_worker_state():
                reservation_recovery = None
                return jsonify({
                    "ok": False,
                    "error": "reservation_intent_save_failed"
                }), 500

        result, error, status = api_get("getOrder", {
            "service_id": selected["service_id"],
            "account_identity": selected_account
        })
        if error:
            return jsonify({"ok": False, **error}), status
        if not isinstance(result, dict):
            return jsonify({"ok": False, "error": "invalid_order_response"}), 502

        order_data = result.get("response")

        if not isinstance(order_data, dict):
            return jsonify({
                "ok": False,
                "error": result.get("error", "invalid_order_response"),
                "retry_after": result.get("retry_after", 0),
                "api": result
            }), 409

        returned_account = (
            order_data.get("account_identity")
            or order_data.get("account")
            or selected_account
        )
        normalized = str(returned_account or "").strip().lstrip("@").lower()
        if normalized != selected_account:
            return jsonify({
                "ok": False,
                "error": "reserved_order_account_mismatch",
                "reconciliation_required": True
            }), 409

        try:
            order_id = int(order_data.get("id"))
            reward = float(order_data.get("reward", selected.get("reward", 0)) or 0)
            if reward < 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "invalid_order_data"}), 502

        url = str(order_data.get("url") or "").strip()
        if not url:
            return jsonify({"ok": False, "error": "incomplete_order_response"}), 502

        try:
            retry_after = max(0, int(
                order_data.get("retry_after", selected.get("delay", 0)) or 0
            ))
        except (TypeError, ValueError):
            retry_after = 0

        new_order = {
            "order_id": order_id,
            "url": url,
            "service_id": order_data.get("service_id", selected["service_id"]),
            "action": "like",
            "reward": reward,
            "retry_after": retry_after,
            "reserved_at": datetime.now(timezone.utc).timestamp(),
            "account_identity": selected_account,
            "account": selected_account
        }

        with state_lock:
            if active_order:
                return jsonify({"ok": False, "error": "active_order_conflict"}), 409
            active_order = new_order
            reservation_recovery = None
            saved = save_worker_state()
            if not saved:
                reservation_recovery = recovery_marker

        if not saved:
            return jsonify({
                "ok": False,
                "error": "order_state_save_failed",
                "order": new_order,
                "reconciliation_required": True
            }), 500

        return jsonify({"ok": True, "existing": False, "order": new_order})
    finally:
        with state_lock:
            order_request_in_progress = False


def clear_active_order_if_matches(order_id, account):
    """Retire uniquement la réservation locale exactement identifiée."""
    global active_order

    with state_lock:
        current = active_order
        if (
            not isinstance(current, dict)
            or current.get("order_id") != order_id
            or normalized_order_account(current) != account
        ):
            return False, "active_order_changed"

        previous_order = active_order
        active_order = None

        if not save_worker_state():
            active_order = previous_order
            return False, "worker_state_save_failed"

    return True, None


@app.post("/api/work/check")
def check_order():
    if not check_lock.acquire(blocking=False):
        with state_lock:
            order = dict(active_order) if active_order else None
        return jsonify({
            "ok": True,
            "completed": False,
            "pending": True,
            "verification_in_progress": True,
            "retry_after": 3,
            "message": "Une vérification de cette tâche est déjà en cours.",
            "order": order
        })

    try:
        return _check_order_impl()
    finally:
        check_lock.release()


def _check_order_impl():
    global active_order

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({"ok": False, "error": "no_active_order"}), 404

    account = normalized_order_account(order)
    if not account:
        return jsonify({
            "ok": False,
            "completed": False,
            "error": "active_order_account_missing"
        }), 409

    if order.get("service_id") is None:
        return jsonify({
            "ok": False,
            "completed": False,
            "error": "active_order_service_id_missing",
            "message": "Cette ancienne réservation ne contient pas son service_id."
        }), 409

    result, error, status = api_get("check", {
        "order_id": order["order_id"],
        "service_id": order["service_id"],
        "account_identity": account
    })

    if error:
        save_prsocial_diagnostic("CHECK_TRANSPORT_ERROR", {
            "order_id": order.get("order_id"),
            "account_identity": account,
            "http_status": status,
            "error": error.get("error") if isinstance(error, dict) else str(error)
        })
        return jsonify({"ok": False, **error}), status

    if not isinstance(result, dict):
        return jsonify({
            "ok": False,
            "error": "invalid_check_response"
        }), 502

    app.logger.warning(
        "PRSOCIAL_CHECK_DIAG %s",
        json.dumps({
            "order_id": order.get("order_id"),
            "account_identity": account,
            "ok": result.get("ok"),
            "status": result.get("status"),
            "pending": result.get("pending"),
            "retry_after": result.get("retry_after"),
            "error": result.get("error")
        }, ensure_ascii=False)
    )
    save_prsocial_diagnostic("CHECK_RESULT", {
        "order_id": order.get("order_id"),
        "account_identity": account,
        "api_ok": result.get("ok"),
        "status": result.get("status"),
        "pending": result.get("pending"),
        "retry_after": result.get("retry_after"),
        "error": result.get("error")
    })

    if result.get("ok") is True:
        if result.get("status") == "on_check":
            try:
                retry_after = int(result.get("retry_after", 60))
                if retry_after <= 0:
                    retry_after = 60
            except (TypeError, ValueError):
                retry_after = 60

            return jsonify({
                "ok": True,
                "completed": False,
                "pending": True,
                "retry_after": retry_after,
                "message": "Vérification PR.SOCIAL en attente.",
                "order": order,
                "api": result
            })

        reward = result.get("reward", order.get("reward", 0))
        if not save_confirmed_reward(order, reward):
            return jsonify({
                "ok": False,
                "completed": False,
                "error": "reward_save_failed",
                "message": "La tâche est conservée : récompense non enregistrée."
            }), 500

        with state_lock:
            if (
                not active_order
                or active_order.get("order_id") != order["order_id"]
                or normalized_order_account(active_order) != account
            ):
                return jsonify({
                    "ok": False,
                    "completed": False,
                    "error": "active_order_changed",
                    "message": "La tâche active a changé. Vérifie son état."
                }), 409

            previous_order = active_order
            active_order = None

            if not save_worker_state():
                active_order = previous_order
                return jsonify({
                    "ok": False,
                    "completed": False,
                    "error": "worker_state_save_failed",
                    "message": "La tâche n'a pas pu être clôturée localement."
                }), 500

        return jsonify({
            "ok": True,
            "completed": True,
            "pending": False,
            "order_id": order["order_id"],
            "account": account,
            "reward": reward,
            "message": "Tâche confirmée et récompense enregistrée."
        })

    if result.get("error") == "order_not_taken":
        cleared, clear_error = clear_active_order_if_matches(
            order["order_id"], account
        )
        if not cleared:
            return jsonify({
                "ok": False,
                "completed": False,
                "error": clear_error,
                "message": "La réservation locale n'a pas été modifiée."
            }), 409

        return jsonify({
            "ok": True,
            "completed": False,
            "released": True,
            "already_unassigned": True,
            "error": "order_not_taken",
            "message": "PR.SOCIAL confirme que cette tâche n'est plus attribuée."
        })

    # Toute erreur de vérification conserve la réservation.
    return jsonify({
        "ok": False,
        "completed": False,
        "error": result.get("error", "check_not_confirmed"),
        "message": "La tâche reste réservée. Seule une libération manuelle peut la libérer.",
        "order": order,
        "api": result
    }), 409


@app.post("/api/work/recovery/confirm")
def confirm_reservation_recovery():
    global reservation_recovery

    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirmed") is not True:
        return jsonify({"ok": False, "error": "explicit_confirmation_required"}), 400

    with state_lock:
        if not reservation_recovery:
            return jsonify({"ok": False, "error": "no_recovery_required"}), 404
        if active_order:
            return jsonify({"ok": False, "error": "active_order_must_be_released_or_checked"}), 409
        if work_enabled or order_request_in_progress:
            return jsonify({"ok": False, "error": "worker_must_be_stopped"}), 409

        previous_marker = reservation_recovery
        reservation_recovery = None
        if not save_worker_state():
            reservation_recovery = previous_marker
            return jsonify({"ok": False, "error": "worker_state_save_failed"}), 500

    return jsonify({
        "ok": True,
        "cleared": True,
        "confirmation_source": "user_attestation",
        "message": "Verrou retiré après confirmation manuelle. Cette confirmation n'est pas une preuve fournie par l'API PR.SOCIAL."
    })


@app.post("/api/work/ignore")
def ignore_order():
    if not check_lock.acquire(timeout=25):
        return jsonify({
            "ok": False,
            "error": "task_operation_in_progress",
            "message": "La vérification est toujours en cours. La tâche est conservée.",
            "retry_after": 3
        }), 409

    try:
        return _ignore_order_impl()
    finally:
        check_lock.release()


def _ignore_order_impl():
    global active_order

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({
            "ok": False,
            "error": "no_active_order"
        }), 404

    original_account = normalized_order_account(order)
    if not original_account:
        return jsonify({
            "ok": False,
            "error": "order_account_missing"
        }), 409

    order_id = order.get("order_id")
    if not order_id:
        return jsonify({
            "ok": False,
            "error": "order_id_missing"
        }), 409

    service_id = order.get("service_id")
    if service_id is None:
        return jsonify({
            "ok": False,
            "error": "order_service_id_missing"
        }), 409

    result, error, status = api_get("ignore", {
        "order_id": order_id,
        "service_id": service_id,
        "account_identity": original_account
    })

    if error:
        return jsonify({"ok": False, **error}), status

    if isinstance(result, dict) and result.get("error") == "order_not_taken":
        cleared, clear_error = clear_active_order_if_matches(
            order_id, original_account
        )
        if not cleared:
            return jsonify({
                "ok": False,
                "error": clear_error
            }), 409

        return jsonify({
            "ok": True,
            "released": True,
            "already_unassigned": True,
            "message": "La tâche n'était déjà plus attribuée à ce compte."
        })

    if not isinstance(result, dict) or result.get("ok") is not True:
        return jsonify({
            "ok": False,
            "error": (
                result.get("error", "ignore_failed")
                if isinstance(result, dict)
                else "invalid_ignore_response"
            )
        }), 409

    with state_lock:
        current = active_order

        if (
            not isinstance(current, dict)
            or current.get("order_id") != order_id
            or normalized_order_account(current) != original_account
        ):
            return jsonify({
                "ok": False,
                "error": "active_order_changed_after_release"
            }), 409

        previous_order = active_order
        active_order = None

        if not save_worker_state():
            active_order = previous_order
            return jsonify({
                "ok": False,
                "error": "worker_state_save_failed",
                "released_remotely": True,
                "local_order_restored": True
            }), 500

    return jsonify({
        "ok": True,
        "released": True
    })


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
