import os
import json
import time
import hmac
from pathlib import Path
from functools import wraps
from threading import Lock, Thread, Event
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
OFFLINE_TEST_MODE = False
ACCOUNT_IDENTITY = "reinalove436"

work_enabled = False
active_order = None
verification_queue = []
verification_in_progress = False
verification_thread = None
verification_stop_event = Event()
service_cursor = 0
api_cooldowns = {}
state_lock = Lock()
order_request_in_progress = False
order_operation_lock = Lock()


def serialize_order_operation(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        with order_operation_lock:
            return func(*args, **kwargs)
    return wrapper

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


def save_confirmed_reward(order, reward):
    """Enregistre une récompense par commande et compte sans perdre l'historique."""
    if not isinstance(order, dict) or order.get("action") != "follow":
        return False
    import math

    order_id = str(order.get("order_id") or "").strip()
    account = str(
        order.get("account_identity")
        or order.get("account")
        or order.get("username")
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


def configure_android(data_dir, api_token, account_identity="reinalove436",
                     api_base="https://api.pr.social/api/v1", html_path=None,
                     local_auth_token=None, offline_test_mode=False):
    """Configuration transmise par l'application Android au démarrage."""
    global STATE_FILE, REWARDS_FILE, API_TOKEN, ACCOUNT_IDENTITY, API_BASE, HTML_FILE, LOCAL_AUTH_TOKEN, OFFLINE_TEST_MODE
    global work_enabled, active_order, verification_queue, service_cursor, api_cooldowns, order_request_in_progress
    private_dir = Path(data_dir)
    private_dir.mkdir(parents=True, exist_ok=True)
    STATE_FILE = private_dir / ".worker_state.json"
    REWARDS_FILE = private_dir / ".confirmed_rewards.json"
    API_TOKEN = api_token or ""
    ACCOUNT_IDENTITY = "reinalove436"
    API_BASE = (api_base or "https://api.pr.social/api/v1").rstrip("/")
    HTML_FILE = Path(html_path) if html_path else None
    LOCAL_AUTH_TOKEN = local_auth_token or ""
    OFFLINE_TEST_MODE = bool(offline_test_mode)

    if OFFLINE_TEST_MODE:
        API_TOKEN = ""
        work_enabled = False
        active_order = None
        verification_queue = []
        service_cursor = 0
        api_cooldowns = {}
        order_request_in_progress = False
    else:
        restore_worker_state()

    return True


def enregistrer_api_cooldown(error_data, service_id=None):
    """Enregistre uniquement les cooldowns PR.SOCIAL avec retry_after valide."""
    global api_cooldowns

    if not isinstance(error_data, dict):
        return {"saved": False, "reason": "invalid_error"}

    code = str(error_data.get("error", error_data.get("code", ""))).lower()
    raw = error_data.get("retry_after")

    if isinstance(raw, bool):
        return {"saved": False, "reason": "retry_after_missing"}

    try:
        seconds = int(raw)
        if seconds < 0 or str(raw).strip() != str(seconds):
            raise ValueError
    except (TypeError, ValueError):
        return {"saved": False, "reason": "retry_after_invalid"}

    scope = None
    key = None

    if code == "flood":
        scope, key = "global", "global"
    elif code in ("account_limit", "account_paused"):
        scope, key = "account", "account"
    elif code == "empty" and service_id is not None:
        scope, key = "service", str(service_id)
    else:
        return {"saved": False, "reason": "error_not_cooldown"}

    with state_lock:
        if scope == "service":
            services = api_cooldowns.setdefault("services", {})
            if not isinstance(services, dict):
                services = {}
                api_cooldowns["services"] = services
            services[key] = time.time() + seconds
        else:
            api_cooldowns[key] = time.time() + seconds

        saved = save_worker_state()

    return {
        "saved": saved,
        "scope": scope,
        "seconds": seconds,
        "reason": code
    }


def api_cooldown_remaining(service_id=None):
    """Retourne le délai restant applicable, sans créer de délai artificiel."""
    now = time.time()
    candidates = []

    for key in ("global", "account"):
        try:
            until = float(api_cooldowns.get(key, 0))
            if until > now:
                candidates.append(until)
        except (TypeError, ValueError):
            pass

    services = api_cooldowns.get("services", {})
    if service_id is not None and isinstance(services, dict):
        try:
            until = float(services.get(str(service_id), 0))
            if until > now:
                candidates.append(until)
        except (TypeError, ValueError):
            pass

    return max(0, int(max(candidates) - now + 0.999)) if candidates else 0


def save_worker_state():
    state = {
        "work_enabled": work_enabled,
        "active_order": active_order,
        "verification_queue": verification_queue,
        "service_cursor": service_cursor,
        "api_cooldowns": api_cooldowns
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
    global work_enabled, active_order, verification_queue, service_cursor, api_cooldowns

    work_enabled = False
    active_order = None
    verification_queue = []
    service_cursor = 0
    api_cooldowns = {}

    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return

        work_enabled = False  # Redémarrage : reprise uniquement après action manuelle

        order = state.get("active_order")
        if (isinstance(order, dict) and order.get("action") == "follow"
                and order.get("order_id") and order.get("url")
                and order_matches_configured_account(order)):
            active_order = order

        raw_queue = state.get("verification_queue", [])
        verification_queue = []
        seen_order_ids = set()

        if isinstance(raw_queue, list):
            for queued_order in raw_queue:
                if not isinstance(queued_order, dict):
                    continue
                if queued_order.get("action") != "follow":
                    continue
                if not queued_order.get("order_id") or not queued_order.get("url"):
                    continue
                if not order_matches_configured_account(queued_order):
                    continue

                queued_id = str(queued_order["order_id"])
                if queued_id in seen_order_ids:
                    continue
                if active_order and str(active_order.get("order_id")) == queued_id:
                    continue

                seen_order_ids.add(queued_id)
                verification_queue.append(queued_order)

        service_cursor = max(0, int(state.get("service_cursor", 0)))
        raw_cooldowns = state.get("api_cooldowns", {})
        now = time.time()
        api_cooldowns = {}

        if isinstance(raw_cooldowns, dict):
            for scope in ("global", "account"):
                value = raw_cooldowns.get(scope)
                try:
                    until = float(value)
                    if until > now:
                        api_cooldowns[scope] = until
                except (TypeError, ValueError):
                    pass

            raw_services = raw_cooldowns.get("services", {})
            if isinstance(raw_services, dict):
                valid_services = {}
                for service_id, value in raw_services.items():
                    try:
                        sid = str(int(service_id))
                        until = float(value)
                        if int(service_id) > 0 and until > now:
                            valid_services[sid] = until
                    except (TypeError, ValueError, OverflowError):
                        pass

                if valid_services:
                    api_cooldowns["services"] = valid_services

        # Réécrit l'état restauré sans les délais expirés ou invalides.
        save_worker_state()
    except (OSError, ValueError, TypeError):
        pass



def set_api_token(api_token):
    global API_TOKEN
    API_TOKEN = (api_token or "").strip()
    return bool(API_TOKEN)


def _api_retry_after(response):
    if response.status_code != 429:
        return None

    value = response.headers.get("Retry-After")
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def api_get(endpoint, params=None):
    if OFFLINE_TEST_MODE:
        return None, {"error": "offline_test_mode"}, 503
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
        retry_after = _api_retry_after(response)

        try:
            data = response.json()
        except ValueError:
            error = {"error": "invalid_api_response"}
            if retry_after is not None:
                error["retry_after"] = retry_after
            return None, error, response.status_code if response.status_code >= 400 else 502

        if not isinstance(data, dict):
            return None, {"error": "invalid_api_response"}, 502

        if retry_after is not None and "retry_after" not in data:
            data["retry_after"] = retry_after

        if response.status_code != 200:
            error = dict(data)
            error.setdefault("error", f"http_{response.status_code}")
            return None, error, response.status_code

        return data, None, response.status_code

    except requests.RequestException:
        return None, {"error": "prsocial_connection_failed"}, 502


def api_post(endpoint, payload=None, params=None):
    """Envoie une requête POST JSON à l'API officielle PR.SOCIAL."""
    if OFFLINE_TEST_MODE:
        return None, {"error": "offline_test_mode"}, 503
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
        retry_after = _api_retry_after(response)

        try:
            data = response.json()
        except ValueError:
            error = {"error": "invalid_api_response"}
            if retry_after is not None:
                error["retry_after"] = retry_after
            return None, error, response.status_code if response.status_code >= 400 else 502

        if not isinstance(data, dict):
            return None, {"error": "invalid_api_response"}, 502

        if retry_after is not None and "retry_after" not in data:
            data["retry_after"] = retry_after

        if response.status_code != 200:
            error = dict(data)
            error.setdefault("error", f"http_{response.status_code}")
            return None, error, response.status_code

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
    if OFFLINE_TEST_MODE:
        return jsonify({
            "ok": True,
            "status": 200,
            "simulation": True,
            "data": {"services": [{
                "service_id": 999999,
                "platform": "instagram",
                "action": "follow",
                "available": 1,
                "delay": 15,
                "reward": 0
            }]}
        })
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

    if OFFLINE_TEST_MODE:
        return jsonify({
            "ok": True,
            "status": 200,
            "simulation": True,
            "data": {"accounts": [{
                "username": ACCOUNT_IDENTITY,
                "status": "demo",
                "check_status": "offline_test",
                "followers": 0,
                "posts": 0,
                "tasks_completed": 0
            }]}
        })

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



@app.get("/api/accounts/limits")
def account_limits():
    if OFFLINE_TEST_MODE:
        return jsonify({
            "ok": True,
            "status": 200,
            "simulation": True,
            "data": {"accounts": []}
        })
    data, error, status = api_get("accounts/limits", {
        "usernames": ACCOUNT_IDENTITY
    })

    if error:
        return jsonify({"ok": False, **error}), status

    if not isinstance(data, dict) or data.get("error"):
        return jsonify({
            "ok": False,
            "error": data.get("error", "invalid_limits_response")
            if isinstance(data, dict) else "invalid_limits_response",
            "data": data if isinstance(data, dict) else None
        }), 409

    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        return jsonify({
            "ok": False,
            "error": "invalid_limits_response"
        }), 502

    filtered = [
        account for account in accounts
        if isinstance(account, dict)
        and str(account.get("username", "")).strip().lstrip("@").lower()
        == ACCOUNT_IDENTITY.lower()
    ]

    return jsonify({
        "ok": True,
        "status": status,
        "data": {
            **data,
            "accounts": filtered
        }
    }), 200


@app.post("/api/accounts/add")
def add_accounts():
    if OFFLINE_TEST_MODE:
        return jsonify({"ok": False, "error": "offline_test_mode"}), 503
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

    if any(name.lower() != ACCOUNT_IDENTITY.lower() for name in cleaned):
        return jsonify({
            "ok": False,
            "error": "only_configured_instagram_account_allowed",
            "account": ACCOUNT_IDENTITY
        }), 403

    cleaned = [ACCOUNT_IDENTITY]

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
    if OFFLINE_TEST_MODE:
        return jsonify({"ok": False, "error": "offline_test_mode"}), 503
    # Ne confirmer que le compte Instagram configuré.
    data, error, status = api_get("accounts/confirm", {
        "usernames": ACCOUNT_IDENTITY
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
                if r.get("action") == "follow"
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
    return jsonify({
        "ok": True,
        "enabled": False,
        "active_order_kept": order_kept,
        "saved": saved
    })


@app.get("/api/work/status")
def work_status():
    with state_lock:
        order = dict(active_order) if active_order else None
        enabled = work_enabled

        now = time.time()

        def cooldown_snapshot(value):
            try:
                until = float(value)
            except (TypeError, ValueError, OverflowError):
                return None

            if not (now < until < 1e30):
                return None

            return {
                "remaining_seconds": int(until - now + 0.999),
                "expires_at": until
            }

        cooldown_state = api_cooldowns if isinstance(api_cooldowns, dict) else {}
        global_cooldown = cooldown_snapshot(cooldown_state.get("global", 0))
        account_cooldown = cooldown_snapshot(cooldown_state.get("account", 0))

        raw_services = cooldown_state.get("services", {})
        service_cooldowns = {}

        if isinstance(raw_services, dict):
            for service_id, until in raw_services.items():
                snapshot = cooldown_snapshot(until)
                if snapshot is not None:
                    service_cooldowns[str(service_id)] = snapshot

    matches = order_matches_configured_account(order) if order else True

    return jsonify({
        "ok": True,
        "enabled": enabled,
        "active_order": order,
        "verification_pending": bool(order and order.get("verification_pending")),
        "account_identity": ACCOUNT_IDENTITY,
        "active_order_account_matches": matches,
        "active_order_requires_release": bool(order and not matches),
        "cooldowns": {
            "global": global_cooldown,
            "account": account_cooldown,
            "services": service_cooldowns
        }
    })


@app.post("/api/work/next")
@serialize_order_operation
def next_order():
    global active_order, service_cursor, order_request_in_progress

    if OFFLINE_TEST_MODE:
        with state_lock:
            if not work_enabled:
                return jsonify({"ok": False, "error": "work_stopped"}), 409
            if active_order:
                return jsonify({"ok": True, "existing": True, "order": active_order})
            active_order = {
                "order_id": "SIMULATION-001",
                "url": "",
                "service_id": 999999,
                "action": "follow",
                "reward": 0,
                "retry_after": 0,
                "account_identity": ACCOUNT_IDENTITY,
                "account": ACCOUNT_IDENTITY,
                "simulation": True
            }
            if not save_worker_state():
                active_order = None
                return jsonify({"ok": False, "error": "simulation_state_save_failed"}), 500
            return jsonify({
                "ok": True,
                "existing": False,
                "simulation": True,
                "order": active_order
            })

    with state_lock:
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
        cooldown_remaining = api_cooldown_remaining()
        if cooldown_remaining > 0:
            return jsonify({
                "ok": False,
                "error": "api_cooldown_active",
                "retry_after": cooldown_remaining
            }), 429

        if order_request_in_progress:
            return jsonify({
                "ok": False,
                "error": "order_request_in_progress"
            }), 409
        order_request_in_progress = True

    try:
        # 1. Vérifier que le compte Instagram est déjà confirmé.
        confirm_data, confirm_error, confirm_status = api_get(
            "accounts/confirm",
            {"usernames": ACCOUNT_IDENTITY}
        )

        if confirm_error:
            enregistrer_api_cooldown(confirm_error)
            return jsonify({"ok": False, **confirm_error}), confirm_status

        if not isinstance(confirm_data, dict) or confirm_data.get("error"):
            if isinstance(confirm_data, dict):
                enregistrer_api_cooldown(confirm_data)
            return jsonify({
                "ok": False,
                "error": "invalid_confirmation_response"
            }), 502

        confirm_accounts = confirm_data.get("accounts")
        if not isinstance(confirm_accounts, list):
            return jsonify({
                "ok": False,
                "error": "invalid_confirmation_response"
            }), 502

        expected = ACCOUNT_IDENTITY.strip().lstrip("@").lower()
        confirmed_account = next(
            (
                item for item in confirm_accounts
                if isinstance(item, dict)
                and str(item.get("username", "")).strip().lstrip("@").lower() == expected
            ),
            None
        )

        if not confirmed_account or confirmed_account.get("state") != "confirmed":
            return jsonify({
                "ok": False,
                "error": "account_not_confirmed",
                "confirmation": confirmed_account
            }), 409

        # 2. Vérifier les limites Follow avant toute réservation.
        limits_data, limits_error, limits_status = api_get(
            "accounts/limits",
            {"usernames": ACCOUNT_IDENTITY}
        )

        if limits_error:
            enregistrer_api_cooldown(limits_error)
            return jsonify({"ok": False, **limits_error}), limits_status

        if not isinstance(limits_data, dict):
            return jsonify({
                "ok": False,
                "error": "invalid_account_limits_format"
            }), 409

        if limits_data.get("error"):
            enregistrer_api_cooldown(limits_data)
            return jsonify({
                "ok": False,
                "error": "account_limits_api_error"
            }), 409

        if limits_data.get("limited") is True:
            return jsonify({
                "ok": False,
                "error": "account_limits_reported_limited",
                "limited": True
            }), 409

        if limits_data.get("limited") is not False:
            return jsonify({
                "ok": False,
                "error": "account_limits_status_unknown"
            }), 409

        if not isinstance(limits_data.get("accounts"), list):
            return jsonify({
                "ok": False,
                "error": "account_limits_accounts_invalid"
            }), 409

        limit_account = next(
            (
                item for item in limits_data["accounts"]
                if isinstance(item, dict)
                and str(item.get("username", "")).strip().lstrip("@").lower() == expected
            ),
            None
        )

        if limit_account is None:
            return jsonify({
                "ok": False,
                "error": "configured_account_missing_from_limits"
            }), 409

        follow = limit_account.get("follow")

        def valid_counter(counter):
            if not isinstance(counter, dict):
                return False
            used = counter.get("used")
            cap = counter.get("cap")
            if isinstance(used, bool) or isinstance(cap, bool):
                return False
            try:
                used = float(used)
                cap = float(cap)
            except (TypeError, ValueError):
                return False
            return used >= 0 and cap > used

        wait = follow.get("wait") if isinstance(follow, dict) else None
        limit = follow.get("limit") if isinstance(follow, dict) else "invalid"

        if (
            not isinstance(follow, dict)
            or isinstance(wait, bool)
            or not isinstance(wait, (int, float))
            or wait != 0
            or limit not in (None, "")
            or not valid_counter(follow.get("hour"))
            or not valid_counter(follow.get("day"))
        ):
            return jsonify({
                "ok": False,
                "error": "instagram_follow_limit_not_clear",
                "follow_limits": follow
            }), 409

        data, error, status = api_get("services")
        if error:
            enregistrer_api_cooldown(error)
            return jsonify({"ok": False, **error}), status
        if not isinstance(data, dict) or data.get("error"):
            if isinstance(data, dict):
                enregistrer_api_cooldown(data)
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
                "error": "no_instagram_tasks_available"
            }), 404

        available_services.sort(key=lambda item: item["service_id"])

        eligible_services = []
        cooldown_waits = []

        for service in available_services:
            remaining = api_cooldown_remaining(service["service_id"])
            if remaining > 0:
                cooldown_waits.append(remaining)
            else:
                eligible_services.append(service)

        if not eligible_services:
            return jsonify({
                "ok": False,
                "error": "service_cooldowns_active",
                "retry_after": min(cooldown_waits) if cooldown_waits else 0
            }), 429

        available_services = eligible_services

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
            enregistrer_api_cooldown(error, selected["service_id"])
            return jsonify({"ok": False, **error}), status

        if not isinstance(result, dict):
            return jsonify({
                "ok": False,
                "error": "invalid_order_response"
            }), 502

        order_data = result.get("response")

        if not isinstance(order_data, dict):
            if result.get("error"):
                enregistrer_api_cooldown(result, selected["service_id"])

            api_error = result.get("error", "invalid_order_response")
            raw_retry_after = result.get("retry_after")
            if isinstance(raw_retry_after, bool):
                retry_after = None
                retry_after_valid = False
            else:
                try:
                    retry_after = int(raw_retry_after)
                    if retry_after < 0 or str(raw_retry_after).strip() != str(retry_after):
                        raise ValueError
                    retry_after_valid = True
                except (TypeError, ValueError):
                    retry_after = None
                    retry_after_valid = False

            return jsonify({
                "ok": False,
                "error": api_error,
                "retry_after": retry_after,
                "api": result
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

        raw_retry_after = order_data.get("retry_after")
        if raw_retry_after is None:
            raw_retry_after = selected.get("delay")

        if isinstance(raw_retry_after, bool):
            retry_after = None
            retry_after_valid = False
        else:
            try:
                retry_after = int(raw_retry_after)
                if retry_after < 0 or str(raw_retry_after).strip() != str(retry_after):
                    raise ValueError
                retry_after_valid = True
            except (TypeError, ValueError):
                retry_after = None
                retry_after_valid = False

        new_order = {
            "order_id": order_id,
            "url": url,
            "service_id": order_data.get(
                "service_id", selected["service_id"]
            ),
            "action": selected.get("action"),
            "reward": reward,
            "retry_after": retry_after,
            "account_identity": ACCOUNT_IDENTITY,
            "account": ACCOUNT_IDENTITY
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
                "order_id": order_id,
                "account_identity": ACCOUNT_IDENTITY
            })

            if (
                not ignore_error
                and isinstance(ignored, dict)
                and ignored.get("ok") is True
            ):
                with state_lock:
                    if active_order and active_order.get("order_id") == order_id:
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
@serialize_order_operation
def check_order():
    global active_order

    if OFFLINE_TEST_MODE:
        with state_lock:
            if not active_order or not active_order.get("simulation"):
                return jsonify({"ok": False, "error": "no_active_simulation"}), 404
            previous_order = active_order
            active_order = None
            if not save_worker_state():
                active_order = previous_order
                return jsonify({"ok": False, "error": "simulation_state_save_failed"}), 500
            return jsonify({
                "ok": True,
                "completed": False,
                "simulation_completed": True,
                "reward": 0,
                "message": "Simulation clôturée. Aucune action Instagram ni récompense réelle."
            })

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({
            "ok": False,
            "error": "no_active_order"
        }), 404

    if order.get("action") != "follow":
        return jsonify({
            "ok": False,
            "completed": False,
            "error": "active_order_not_follow"
        }), 409

    account = str(
        order.get("account_identity") or order.get("account") or ""
    ).strip().lstrip("@").lower()

    expected_account = str(ACCOUNT_IDENTITY or "").strip().lstrip("@").lower()

    if not account or account != expected_account:
        return jsonify({
            "ok": False,
            "completed": False,
            "error": "active_order_account_mismatch"
        }), 409

    if order.get("verification_pending"):
        return jsonify({
            "ok": True,
            "completed": False,
            "pending": True,
            "error": "verification_already_pending",
            "message": "PR.SOCIAL vérifie déjà cette tâche. Aucun nouvel appel ne sera envoyé.",
            "order": order
        }), 200

    result, error, status = api_get("check", {
        "order_id": order["order_id"],
        "account_identity": ACCOUNT_IDENTITY
    })

    if error:
        enregistrer_api_cooldown(error)
        return jsonify({"ok": False, **error}), status

    if not isinstance(result, dict):
        return jsonify({
            "ok": False,
            "error": "invalid_check_response"
        }), 502

    if result.get("ok") is True and not result.get("error"):
        if result.get("status") == "on_check":
            with state_lock:
                if not active_order or str(active_order.get("order_id")) != str(order.get("order_id")):
                    return jsonify({"ok": False, "completed": False, "error": "active_order_changed"}), 409
                previous_order = dict(active_order)
                active_order["verification_pending"] = True
                active_order["verification_pending_at"] = time.time()
                if not save_worker_state():
                    active_order = previous_order
                    return jsonify({"ok": False, "completed": False, "error": "pending_state_save_failed"}), 500
            return jsonify({
                "ok": True,
                "completed": False,
                "pending": True,
                "message": "PR.SOCIAL vérifie encore cette tâche. Elle reste conservée.",
                "order": dict(active_order),
                "api": result
            })

        reward = result.get("reward", order.get("reward", 0))

        if not save_confirmed_reward(order, reward):
            return jsonify({
                "ok": False,
                "completed": False,
                "error": "reward_save_failed",
                "message": "Impossible d'enregistrer la récompense. La tâche est conservée."
            }), 500

        with state_lock:
            current_account = ""
            if active_order:
                current_account = str(
                    active_order.get("account_identity")
                    or active_order.get("account")
                    or ""
                ).strip().lstrip("@").lower()

            if (
                not active_order
                or active_order.get("order_id") != order["order_id"]
                or current_account != expected_account
            ):
                return jsonify({
                    "ok": False,
                    "completed": False,
                    "error": "active_order_changed",
                    "message": "La récompense est enregistrée, mais la tâche active a changé."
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
            "account": ACCOUNT_IDENTITY,
            "reward": reward,
            "message": "Tâche confirmée et récompense enregistrée."
        })

    api_error = result.get("error", "check_not_confirmed")
    enregistrer_api_cooldown(result)

    if api_error in (
        "order_not_taken",
        "account_not_linked",
        "account_identity_invalid",
        "completion_not_registered"
    ):
        with state_lock:
            if (
                active_order
                and active_order.get("order_id") == order["order_id"]
            ):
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
@serialize_order_operation
def ignore_order():
    global active_order

    if OFFLINE_TEST_MODE:
        with state_lock:
            previous_order = active_order
            active_order = None
            if not save_worker_state():
                active_order = previous_order
                return jsonify({"ok": False, "error": "simulation_state_save_failed"}), 500
            return jsonify({"ok": True, "released": True, "simulation": True})

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({
            "ok": False,
            "error": "no_active_order"
        }), 404

    if order.get("action") != "follow":
        return jsonify({
            "ok": False,
            "error": "active_order_not_follow"
        }), 409

    original_account = normalized_order_account(order)
    if original_account != ACCOUNT_IDENTITY.strip().lstrip("@").lower():
        return jsonify({
            "ok": False,
            "error": "active_order_account_mismatch"
        }), 409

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

    result, error, status = api_get("ignore", {
        "order_id": order_id,
        "account_identity": original_account
    })

    if error:
        enregistrer_api_cooldown(error)
        return jsonify({"ok": False, **error}), status

    if not isinstance(result, dict) or result.get("ok") is not True:
        if isinstance(result, dict):
            enregistrer_api_cooldown(result)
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
    restore_worker_state()
    start_server()


def diagnostic_account_limits(api_token, username="reinalove436"):
    """Une seule lecture accounts/limits. Aucun état du worker modifié."""
    if not isinstance(api_token, str) or not api_token.strip():
        return json.dumps({"ok": False, "error": "token_unavailable"})

    try:
        response = requests.get(
            f"{API_BASE}/accounts/limits",
            params={
                "api_token": api_token,
                "usernames": username
            },
            timeout=20
        )
    except requests.RequestException:
        return json.dumps({"ok": False, "error": "prsocial_connection_failed"})

    try:
        payload = response.json()
    except ValueError:
        return json.dumps({
            "ok": False,
            "http_status": response.status_code,
            "error": "invalid_api_response"
        })

    if not isinstance(payload, dict):
        return json.dumps({
            "ok": False,
            "http_status": response.status_code,
            "error": "invalid_api_response"
        })

    result = {
        "ok": response.status_code == 200 and not payload.get("error"),
        "http_status": response.status_code
    }

    for key in ("error", "retry_after", "limited", "warmup", "rest_until"):
        if key in payload:
            result[key] = payload[key]

    accounts = payload.get("accounts")
    if isinstance(accounts, list):
        result["accounts"] = []
        for account in accounts:
            if not isinstance(account, dict):
                continue
            found = str(account.get("username", "")).strip().lstrip("@").lower()
            if found != username.strip().lstrip("@").lower():
                continue

            safe_account = {"username": account.get("username")}
            follow = account.get("follow")
            if isinstance(follow, dict):
                safe_follow = {}
                for key in ("wait", "limit"):
                    if key in follow:
                        safe_follow[key] = follow[key]
                for key in ("hour", "day"):
                    counter = follow.get(key)
                    if isinstance(counter, dict):
                        safe_follow[key] = {
                            k: counter[k] for k in ("used", "cap") if k in counter
                        }
                    elif key in follow:
                        safe_follow[key] = "invalid_format"
                safe_account["follow"] = safe_follow
            safe_account["follow_format_valid"] = isinstance(follow, dict)
            result["accounts"].append(safe_account)
    else:
        result["accounts_format_valid"] = False

    return json.dumps(result, ensure_ascii=False)
