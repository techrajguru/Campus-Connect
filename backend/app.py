import os
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_cors import CORS
from markupsafe import escape
from postgrest import APIError
from supabase import Client, create_client


# Load the .env file next to this file, even when the app is started elsewhere.
load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})


def create_supabase_client() -> Client:
    """Create the Supabase client after checking local configuration."""
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()

    missing = [
        name
        for name, value in (
            ("SUPABASE_URL", url),
            ("SUPABASE_PUBLISHABLE_KEY", key),
        )
        if not value
    ]
    if missing:
        names = ", ".join(missing)
        raise RuntimeError(
            f"Missing required environment variable(s): {names}. "
            "Set them in the .env file beside app.py."
        )

    if not url.startswith("https://"):
        raise RuntimeError("SUPABASE_URL must be the HTTPS project URL from Supabase.")

    try:
        return create_client(url, key)
    except (TypeError, ValueError) as error:
        # Avoid including the URL or key in startup output.
        raise RuntimeError(
            "Supabase client configuration is invalid. Check the project URL and "
            "publishable key in .env."
        ) from error


try:
    supabase = create_supabase_client()
except RuntimeError as error:
    # Fail with a useful setup message instead of a confusing SDK traceback.
    raise SystemExit(str(error)) from error


@app.get("/")
def index():
    try:
        response = supabase.table("users").select("email").execute()
    except APIError:
        # This can be caused by a missing table, grants, or an RLS policy.
        app.logger.exception("Supabase rejected the users query")
        return "Could not load users. Check the users table, grants, and RLS policy.", 502
    except Exception:
        # Covers network/transport failures while keeping credential data out of
        # the response sent to the browser.
        app.logger.exception("Could not connect to Supabase")
        return "Could not connect to Supabase. Check the project URL and network.", 503

    emails = [user.get("email", "") for user in response.data]
    items = "".join(f"<li>{escape(email)}</li>" for email in emails)
    return f"<h1>Users</h1><ul>{items}</ul>"


def database_error_response(message="A database request failed."):
    """Return a consistent JSON error without exposing database details."""
    app.logger.exception(message)
    return jsonify({"error": message}), 500


def valid_uuid(value):
    try:
        UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


@app.get("/api/events")
def get_events():
    try:
        result = supabase.table("events").select("*").execute()
        return jsonify(result.data), 200
    except APIError:
        return database_error_response("Could not fetch events.")
    except Exception:
        return database_error_response("Could not connect to the database.")


@app.get("/api/events/<event_id>")
def get_event(event_id):
    if not valid_uuid(event_id):
        return jsonify({"error": "Event id must be a valid UUID."}), 400
    try:
        result = (
            supabase.table("events")
            .select("*")
            .eq("id", event_id)
            .limit(1)
            .execute()
        )
        if not result.data:
            return jsonify({"error": "Event not found."}), 404
        return jsonify(result.data[0]), 200
    except APIError:
        return database_error_response("Could not fetch the event.")
    except Exception:
        return database_error_response("Could not connect to the database.")


@app.post("/api/registrations")
def create_registration():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object."}), 400

    user_id = payload.get("user_id")
    event_id = payload.get("event_id")
    if not user_id or not event_id:
        return jsonify({"error": "Both user_id and event_id are required."}), 400
    if not valid_uuid(user_id) or not valid_uuid(event_id):
        return jsonify({"error": "user_id and event_id must be valid UUIDs."}), 400

    try:
        user_result = (
            supabase.table("users").select("id").eq("id", user_id).limit(1).execute()
        )
        if not user_result.data:
            return jsonify({"error": "User not found."}), 404

        event_result = (
            supabase.table("events")
            .select("id,capacity")
            .eq("id", event_id)
            .limit(1)
            .execute()
        )
        if not event_result.data:
            return jsonify({"error": "Event not found."}), 404
        event = event_result.data[0]

        existing = (
            supabase.table("registrations")
            .select("id")
            .eq("user_id", user_id)
            .eq("event_id", event_id)
            .limit(1)
            .execute()
        )
        if existing.data:
            return jsonify({"error": "User is already registered for this event."}), 409

        registrations = (
            supabase.table("registrations")
            .select("id")
            .eq("event_id", event_id)
            .execute()
        )
        capacity = event.get("capacity")
        if capacity is not None and len(registrations.data) >= capacity:
            return jsonify({"error": "Event is at full capacity."}), 409

        created = (
            supabase.table("registrations")
            .insert({"user_id": user_id, "event_id": event_id})
            .execute()
        )
        registration = created.data[0] if created.data else {
            "user_id": user_id,
            "event_id": event_id,
        }
        return jsonify(registration), 201
    except APIError:
        return database_error_response("Could not create the registration.")
    except Exception:
        return database_error_response("Could not connect to the database.")


@app.get("/api/me/registrations")
def get_my_registrations():
    user_id = request.args.get("user_id", "").strip()
    if not user_id:
        return jsonify({"error": "The user_id query parameter is required."}), 400
    if not valid_uuid(user_id):
        return jsonify({"error": "user_id must be a valid UUID."}), 400

    try:
        user_result = (
            supabase.table("users").select("id").eq("id", user_id).limit(1).execute()
        )
        if not user_result.data:
            return jsonify({"error": "User not found."}), 404

        result = (
            supabase.table("registrations")
            .select("id,user_id,event_id,created_at,events(id,title,status,capacity,organizer_id)")
            .eq("user_id", user_id)
            .execute()
        )
        return jsonify(result.data), 200
    except APIError:
        return database_error_response("Could not fetch registrations.")
    except Exception:
        return database_error_response("Could not connect to the database.")


@app.get("/api/events/<event_id>/registrations")
def get_event_registrations(event_id):
    if not valid_uuid(event_id):
        return jsonify({"error": "Event id must be a valid UUID."}), 400
    try:
        event_result = (
            supabase.table("events").select("id").eq("id", event_id).limit(1).execute()
        )
        if not event_result.data:
            return jsonify({"error": "Event not found."}), 404

        result = (
            supabase.table("registrations")
            .select("id,event_id,user_id,created_at,users(id,email,role)")
            .eq("event_id", event_id)
            .execute()
        )
        return jsonify(result.data), 200
    except APIError:
        return database_error_response("Could not fetch event attendees.")
    except Exception:
        return database_error_response("Could not connect to the database.")


if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "false").lower() == "true")
