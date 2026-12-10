import os
from pathlib import Path
from dotenv import load_dotenv
import requests
from flask import Flask, jsonify, send_file

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)

API_BASE = os.getenv(
    "PRSOCIAL_API_BASE",
    "https://api.pr.social/api/v1"
).rstrip("/")

API_TOKEN = os.getenv("PRSOCIAL_API_TOKEN", "")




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
    if not API_TOKEN:
        return jsonify({
            "ok": False,
            "error": "api_token_not_configured"
        }), 503

    try:
        response = requests.get(
            f"{API_BASE}/services",
            params={"api_token": API_TOKEN},
            timeout=20
        )

        try:
            data = response.json()
        except ValueError:
            return jsonify({
                "ok": False,
                "status": response.status_code,
                "error": "invalid_api_response"
            }), 502

        api_error = data.get("error") if isinstance(data, dict) else None
        success = response.ok and not api_error

        return jsonify({
            "ok": success,
            "status": response.status_code,
            "error": api_error,
            "data": data
        }), response.status_code if response.status_code >= 400 else (502 if api_error else 200)

    except requests.RequestException:
        return jsonify({
            "ok": False,
            "error": "prsocial_connection_failed"
        }), 502


@app.get("/api/accounts")
def accounts():
    if not API_TOKEN:
        return jsonify({
            "ok": False,
            "error": "api_token_not_configured"
        }), 503

    try:
        response = requests.get(
            f"{API_BASE}/accounts",
            params={
                "api_token": API_TOKEN,
                "platform": "instagram",
                "page": 1,
                "limit": 100
            },
            timeout=15
        )

        try:
            data = response.json()
        except ValueError:
            return jsonify({
                "ok": False,
                "error": "invalid_api_response"
            }), 502

        api_error = data.get("error") if isinstance(data, dict) else None
        success = response.ok and not api_error

        return jsonify({
            "ok": success,
            "status": response.status_code,
            "error": api_error,
            "data": data
        }), response.status_code if response.status_code >= 400 else (502 if api_error else 200)

    except requests.RequestException:
        return jsonify({
            "ok": False,
            "error": "prsocial_connection_failed"
        }), 502



if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=False
    )
