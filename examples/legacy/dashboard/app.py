from flask import Flask, render_template, jsonify, request, redirect, url_for, session
from supabase import create_client, Client
import os
import secrets
import json
import re
import subprocess
import socket
from datetime import datetime, timezone
from dotenv import load_dotenv
from agno.tools.exa import ExaTools

load_dotenv()  # before the key is read, so a key in .env is used

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)  # Required for session


def check_supabase_reachable(url, name):
    """Check if Supabase URL is DNS-resolvable and reachable before creating client."""
    from urllib.parse import urlparse

    hostname = urlparse(url).hostname
    try:
        socket.getaddrinfo(hostname, 443)
        print(f"[OK] {name} Supabase reachable: {hostname}")
        return True
    except socket.gaierror as e:
        print(f"[FAIL] {name} Supabase UNREACHABLE: {hostname} - {e}")
        print(f"  -> Check if the Supabase project exists and the URL is correct.")
        return False


def get_supabase_client(url, key, name):
    if not url or not key:
        print(f"Critical: Missing URL or key for Supabase {name}")
        return None
    if not check_supabase_reachable(url, name):
        print(f"Critical: Cannot reach Supabase {name} at {url}")
        return None
    try:
        return create_client(url, key)
    except Exception as e:
        print(f"Critical: Failed to initialize Supabase {name}: {e}")
        return None


# Hunter Agent Supabase
HUNTER_URL = os.environ.get("HUNTER_SUPABASE_URL", "")
HUNTER_KEY = os.environ.get("HUNTER_SUPABASE_KEY", "")
EXA_API_KEY = os.environ.get("EXA_API_KEY", "")

hunter_db = get_supabase_client(HUNTER_URL, HUNTER_KEY, "Hunter")
exa_tools = ExaTools(api_key=EXA_API_KEY, text=True)

# Invoice Agent Supabase
INVOICE_URL_HARDCODED = os.environ.get("INVOICE_SUPABASE_URL", "")
INVOICE_KEY_HARDCODED = os.environ.get("INVOICE_SUPABASE_KEY", "")
invoice_db = get_supabase_client(
    INVOICE_URL_HARDCODED, INVOICE_KEY_HARDCODED, "Invoice"
)


# Global Error Handler: Prevents the server from exiting on uncaught exceptions
@app.errorhandler(500)
@app.errorhandler(Exception)
def handle_error(e):
    app.logger.error("Unhandled error", exc_info=e)
    # Instead of crashing, we gracefully inform the user
    return (
        "<h3>⚠️ Internal Dashboard Error</h3><p>See the server log for details.</p><p><a href='/'>Click here to refresh and try again.</a></p>",
        500,
    )


# ... (Helper functions: build_query, score_intent, extract_company_name, hunter_agent_search remain same) ...
# Copying existing helpers just to be safe with context replacement
def build_query(city, segment):
    if segment == "Coworking":
        return f"{city} coworking space opening OR expansion OR new center"
    elif segment == "Architect":
        return f"{city} design and build commercial office fit-out project"
    elif segment == "Corporate":
        return f"{city} new office campus expansion facility manager"
    return f"{city} office expansion"


def score_intent(text):
    text = text.lower()
    if "expansion" in text or "new office" in text or "opening" in text:
        return 9
    if "renovation" in text or "fit-out" in text:
        return 7
    return 4


def extract_company_name(title):
    keywords = ["adds", "expands", "opens", "enters", "launches", "debuts"]
    title_lower = title.lower()
    for word in keywords:
        if word in title_lower:
            index = title_lower.index(word)
            return title[:index].strip()
    return " ".join(title.split()[:3])


def hunter_agent_search(city, segment, limit):
    query = build_query(city, segment)
    search_results_json = exa_tools.search_exa(query=query, num_results=int(limit))
    try:
        results = json.loads(search_results_json)
    except:
        results = []

    leads = []
    for r in results:
        text_content = r.get("text", "")
        leads.append(
            {
                "company": extract_company_name(r.get("title", "")),
                "website": r.get("url", ""),
                "intent_signal": (text_content or "")[:120],
                "intent_score": score_intent(text_content or ""),
                "city": city,
                "segment": segment,
                "status": "NEW",  # Default status for new leads
            }
        )
    return leads


def parse_strategies():
    strategies = []
    try:
        path = os.path.join(
            os.path.dirname(__file__), "..", "strategist_agent", "great.md"
        )
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        sections = content.split("---")
        for section in sections:
            section = section.strip()
            if not section or not section.startswith("##"):
                continue
            lines = section.split("\n")
            title = lines[0].replace("##", "").strip()
            hook = "N/A"
            reflection = "N/A"
            for i, line in enumerate(lines):
                if "**Hook:**" in line:
                    hook = line.split("**Hook:**")[1].strip()
                if "**Strategy Reflection:**" in line:
                    reflection = line.split("**Strategy Reflection:**")[1].strip()
            strategies.append(
                {"company": title, "hook": hook, "reflection": reflection}
            )
    except:
        pass
    return strategies


@app.route("/")
def dashboard():
    if not hunter_db:
        return (
            "<h3>⚠️ Hunter Supabase is not reachable.</h3>"
            f"<p>URL: {HUNTER_URL}</p>"
            "<p>The Supabase project may be paused, deleted, or the URL is incorrect.</p>"
            "<p>Go to <a href='https://supabase.com/dashboard'>Supabase Dashboard</a> to check your project, then update HUNTER_URL in dashboard/app.py.</p>",
            503,
        )

    query = hunter_db.table("leads").select("*").order("created_at", desc=True)

    last_search_time = session.get("last_search_time")
    search_limit = session.get("search_limit", 10)  # Default to 10 if not set

    if last_search_time:
        # Show leads created AFTER the search button was clicked (with a small buffer)
        query = query.gte("created_at", last_search_time).limit(int(search_limit))
    else:
        # Fallback: Show latest 10
        query = query.limit(10)

    try:
        leads = query.execute().data
    except Exception as e:
        print(f"Error fetching leads: {e}")
        leads = []

    if not invoice_db:
        invoices = []
    else:
        try:
            invoices = (
                invoice_db.table("invoices")
                .select("*")
                .order("created_at", desc=True)
                .limit(5)
                .execute()
                .data
            )
        except Exception as e:
            print(f"Error fetching invoices: {e}")
            invoices = []

    strategies = parse_strategies()
    return render_template(
        "dashboard.html", leads=leads, invoices=invoices, strategies=strategies
    )


@app.route("/search-leads", methods=["POST"])
def search_leads():
    city = request.form.get("city")
    segment = request.form.get("segment")
    limit = request.form.get("limit", 5)

    session["last_search_time"] = datetime.now(timezone.utc).isoformat()
    session["search_limit"] = limit

    if not hunter_db:
        return jsonify(
            {
                "status": "error",
                "message": f"Hunter Supabase is not reachable at {HUNTER_URL}. "
                "Check if the project exists at https://supabase.com/dashboard",
            }
        ), 503

    try:
        leads = hunter_agent_search(city, segment, limit)
        for lead in leads:
            try:
                hunter_db.table("leads").insert(lead).execute()
            except Exception as e:
                print(f"Error inserting individual lead: {e}")
        return redirect(url_for("dashboard"))
    except Exception as e:
        app.logger.exception("Lead search failed")
        return jsonify(
            {"status": "error", "message": "Search failed. See the server log for details."}
        )


@app.route("/run-strategist", methods=["POST"])
def run_strategist():
    try:
        path = os.path.join(os.path.dirname(__file__), "..", "strategist_agent")
        subprocess.run(["python", "workflow.py"], cwd=path)
        return jsonify({"status": "success"})
    except Exception:
        app.logger.exception("Request failed")
        return jsonify({"status": "error", "message": "Request failed. See the server log."})


@app.route("/create-invoice", methods=["POST"])
def create_invoice_route():
    order_id = request.form.get("order_id")
    if not order_id:
        return jsonify({"status": "error", "message": "Order ID is required"})

    try:
        path = os.path.join(os.path.dirname(__file__), "..", "invoice_system")
        result = subprocess.run(
            ["python", "manual_run.py", "create", order_id],
            cwd=path,
            capture_output=True,
            text=True,
        )

        if "Invoice created successfully" in result.stdout:
            return redirect(url_for("dashboard"))
        else:
            app.logger.error("Invoice creation failed: %s\n%s", result.stdout, result.stderr)
            return jsonify(
                {"status": "error", "message": "Invoice creation failed. See the server log."}
            )
    except Exception:
        app.logger.exception("Request failed")
        return jsonify({"status": "error", "message": "Request failed. See the server log."})


@app.route("/reset-dashboard", methods=["POST"])
def reset_dashboard():
    session.clear()
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5000)
