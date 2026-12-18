import os
import json
import time
from pathlib import Path
from threading import Lock

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_file

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)

API_BASE = os.getenv(
    "PRSOCIAL_API_BASE",
    "https://api.pr.social/api/v1"
).rstrip("/")

API_TOKEN = os.getenv("PRSOCIAL_API_TOKEN", "")
ACCOUNT_IDENTITY = os.getenv(
    "PRSOCIAL_ACCOUNT_IDENTITY",
    "reinalove436"
)

work_enabled = False
active_order = None
service_cursor = 0
reservation_recovery = None
order_request_in_progress = False
RESERVATION_RECOVERY_TTL = 620
state_lock = Lock()

STATE_FILE = Path(__file__).with_name(".worker_state.json")


def save_worker_state():
    state = {
        "work_enabled": work_enabled,
        "active_order": active_order,
        "service_cursor": service_cursor,
        "reservation_recovery": reservation_recovery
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
    global work_enabled, active_order, service_cursor, reservation_recovery

    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return

        work_enabled = state.get("work_enabled") is True

        order = state.get("active_order")
        if isinstance(order, dict) and order.get("order_id") and order.get("url"):
            active_order = order

        service_cursor = max(0, int(state.get("service_cursor", 0)))

        marker = state.get("reservation_recovery")
        if isinstance(marker, dict) and marker.get("started_at") is not None:
            reservation_recovery = marker
            work_enabled = False

    except (OSError, ValueError, TypeError):
        pass


def reconcile_reservation_recovery():
    global reservation_recovery, work_enabled

    with state_lock:
        marker = reservation_recovery
        if not isinstance(marker, dict) or order_request_in_progress:
            return False

        try:
            started_at = float(marker["started_at"])
        except (KeyError, TypeError, ValueError):
            return False

        remaining = RESERVATION_RECOVERY_TTL - (time.time() - started_at)
        if remaining > 0:
            return False

        previous_marker = reservation_recovery
        previous_enabled = work_enabled

        reservation_recovery = None
        work_enabled = marker.get("resume_after_recovery") is True

        if not save_worker_state():
            reservation_recovery = previous_marker
            work_enabled = False
            return False

        return True



restore_worker_state()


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
    page = Path(__file__).resolve().parent.parent / "app" / "index.html"
    return send_file(page)


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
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
    data, error, status = api_get("accounts", {
        "platform": "instagram",
        "page": 1,
        "limit": 100
    })
    if error:
        return jsonify({"ok": False, **error}), status

    return jsonify({
        "ok": status < 400 and not data.get("error"),
        "status": status,
        "data": data
    }), status if status >= 400 else 200


@app.get("/api/accounts/confirm")
def confirm_accounts():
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


@app.post("/api/work/start")
def start_work():
    global work_enabled, reservation_recovery
    with state_lock:
        if isinstance(reservation_recovery, dict):
            reservation_recovery["resume_after_recovery"] = True
            work_enabled = False
        else:
            work_enabled = True
        saved = save_worker_state()
    return jsonify({
        "ok": True,
        "enabled": work_enabled,
        "reservation_recovery": reservation_recovery,
        "saved": saved
    })


@app.post("/api/work/stop")
def stop_work():
    global work_enabled, reservation_recovery
    with state_lock:
        work_enabled = False
        if isinstance(reservation_recovery, dict):
            reservation_recovery["resume_after_recovery"] = False
        saved = save_worker_state()
        order_kept = active_order is not None
    return jsonify({
        "ok": True,
        "enabled": False,
        "active_order_kept": order_kept,
        "reservation_recovery": reservation_recovery,
        "saved": saved
    })


@app.get("/api/work/status")
def work_status():
    reconcile_reservation_recovery()
    with state_lock:
        marker = dict(reservation_recovery) if isinstance(reservation_recovery, dict) else None
        remaining = None
        if marker:
            try:
                remaining = max(
                    0,
                    int(RESERVATION_RECOVERY_TTL - (time.time() - float(marker["started_at"])))
                )
            except (KeyError, TypeError, ValueError):
                remaining = None

        return jsonify({
            "ok": True,
            "enabled": work_enabled,
            "active_order": active_order,
            "active_order_account_matches": (
                active_order.get("account_identity") == ACCOUNT_IDENTITY
                if isinstance(active_order, dict) else None
            ),
            "reservation_recovery": marker,
            "reservation_recovery_remaining": remaining,
            "account_identity": ACCOUNT_IDENTITY
        })


@app.post("/api/work/next")
def next_order():
    global active_order, service_cursor, reservation_recovery
    global order_request_in_progress, work_enabled

    reconcile_reservation_recovery()

    with state_lock:
        if not work_enabled:
            return jsonify({"ok": False, "error": "work_stopped"}), 409
        if active_order:
            return jsonify({
                "ok": True,
                "existing": True,
                "order": active_order
            })
        if reservation_recovery:
            return jsonify({
                "ok": False,
                "error": "reservation_recovery_pending",
                "reservation_recovery": reservation_recovery
            }), 409
        if order_request_in_progress:
            return jsonify({"ok": False, "error": "order_request_in_progress"}), 409

    data, error, status = api_get("services")
    if error:
        return jsonify({"ok": False, **error}), status

    available_services = [
        item for item in data.get("services", [])
        if isinstance(item, dict)
        and item.get("platform") == "instagram"
        and item.get("action") in ("like", "follow")
        and int(item.get("available", 0) or 0) > 0
        and item.get("service_id") is not None
    ]

    if not available_services:
        return jsonify({
            "ok": False,
            "error": "no_instagram_tasks_available"
        }), 404

    available_services.sort(
        key=lambda item: (
            item["action"] != "like",
            int(item["service_id"])
        )
    )

    with state_lock:
        if not work_enabled or active_order or reservation_recovery or order_request_in_progress:
            return jsonify({"ok": False, "error": "work_state_changed"}), 409

        selected = available_services[service_cursor % len(available_services)]
        previous_cursor = service_cursor
        service_cursor += 1

        marker = {
            "started_at": time.time(),
            "service_id": int(selected["service_id"]),
            "action": selected["action"],
            "account_identity": ACCOUNT_IDENTITY,
            "resume_after_recovery": True,
            "status": "awaiting_reservation_result"
        }
        reservation_recovery = marker
        work_enabled = False
        order_request_in_progress = True

        if not save_worker_state():
            reservation_recovery = None
            work_enabled = True
            service_cursor = previous_cursor
            order_request_in_progress = False
            return jsonify({
                "ok": False,
                "error": "reservation_marker_save_failed"
            }), 500

    try:
        result, error, status = api_get("getOrder", {
            "service_id": int(selected["service_id"]),
            "account_identity": ACCOUNT_IDENTITY
        })

        if error:
            return jsonify({
                "ok": False,
                **error,
                "reservation_recovery": reservation_recovery
            }), status

        if not isinstance(result, dict):
            return jsonify({
                "ok": False,
                "error": "invalid_order_response",
                "reservation_recovery": reservation_recovery
            }), 502

        order_data = result.get("response")
        if not isinstance(order_data, dict) or not order_data.get("id") or not order_data.get("url"):
            return jsonify({
                "ok": False,
                "error": result.get("error", "incomplete_order_response"),
                "details": result,
                "reservation_recovery": reservation_recovery
            }), 502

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
            previous_marker = reservation_recovery
            previous_enabled = work_enabled
            previous_order = active_order

            active_order = new_order
            should_continue = (
                isinstance(previous_marker, dict)
                and previous_marker.get("resume_after_recovery") is True
                and previous_enabled is False
            )
            # Le marqueur est posé pendant la réservation : seul un arrêt
            # explicite peut empêcher la reprise après réception de la tâche.
            should_continue = (
                isinstance(previous_marker, dict)
                and previous_marker.get("resume_after_recovery") is True
            )
            reservation_recovery = None
            work_enabled = should_continue

            if not save_worker_state():
                active_order = previous_order
                reservation_recovery = previous_marker
                work_enabled = False
                return jsonify({
                    "ok": False,
                    "error": "worker_state_save_failed",
                    "reservation_recovery": reservation_recovery
                }), 500

        if not should_continue:
            ignored, ignore_error, ignore_status = api_get("ignore", {
                "order_id": new_order["order_id"],
                "account_identity": new_order["account_identity"]
            })

            if not ignore_error and isinstance(ignored, dict) and ignored.get("ok") is True:
                with state_lock:
                    if active_order and active_order.get("order_id") == new_order["order_id"]:
                        previous_order = active_order
                        active_order = None
                        if not save_worker_state():
                            active_order = previous_order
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


def clear_active_order_if_matches(order_id, account_identity):
    """Efface la réservation uniquement si sa sauvegarde réussit."""
    global active_order

    with state_lock:
        current = active_order
        if (not isinstance(current, dict)
                or current.get("order_id") != order_id
                or current.get("account_identity") != account_identity):
            return False, "active_order_changed"

        previous_order = active_order
        active_order = None

        if not save_worker_state():
            active_order = previous_order
            return False, "worker_state_save_failed"

    return True, None


@app.post("/api/work/check")
def check_order():
    global active_order

    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({"ok": False, "error": "no_active_order"}), 404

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

        cleared, clear_error = clear_active_order_if_matches(order["order_id"], order["account_identity"])
        if not cleared:
            return jsonify({
                "ok": False,
                "completed": False,
                "error": clear_error,
                "message": "La tâche confirmée n'a pas pu être clôturée localement."
            }), 500

        return jsonify({
            "ok": True,
            "completed": True,
            "pending": False,
            "reward": result.get("reward", 0),
            "message": "Tâche confirmée par PR.SOCIAL."
        })

    api_error = result.get("error", "check_not_confirmed")

    if api_error == "order_not_taken":
        cleared, clear_error = clear_active_order_if_matches(order["order_id"], order["account_identity"])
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
        }), 200

    if api_error in ("account_not_linked", "account_identity_invalid"):
        cleared, clear_error = clear_active_order_if_matches(order["order_id"], order["account_identity"])
        if not cleared:
            return jsonify({
                "ok": False,
                "completed": False,
                "error": clear_error,
                "message": "La réservation locale n'a pas été modifiée."
            }), 409

    return jsonify({
        "ok": False,
        "completed": False,
        "error": api_error,
        "message": "La tâche n'est pas encore confirmée.",
        "api": result
    }), 409


@app.post("/api/work/ignore")
def ignore_order():
    with state_lock:
        order = dict(active_order) if active_order else None

    if not order:
        return jsonify({"ok": False, "error": "no_active_order"}), 404

    result, error, status = api_get("ignore", {
        "order_id": order["order_id"],
        "account_identity": order["account_identity"]
    })

    if error:
        return jsonify({"ok": False, **error}), status

    if result.get("ok") is True:
        cleared, clear_error = clear_active_order_if_matches(order["order_id"], order["account_identity"])
        if not cleared:
            return jsonify({
                "ok": False,
                "released": False,
                "error": clear_error,
                "message": "PR.SOCIAL a répondu, mais la réservation locale est conservée."
            }), 500

        return jsonify({"ok": True, "released": True})

    return jsonify({
        "ok": False,
        "error": result.get("error", "ignore_failed")
    }), 409


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=False
    )
