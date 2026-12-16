# AI sales agent (first version)
    pip install -r requirements.txt
    export GEMINI_API_KEY=... ADMIN_TOKEN=...
    uvicorn app:app
Chat: http://localhost:8000 . Admin (send header x-token): POST /jobs/followups, GET /report.

Not done yet: deployment, a real follow-up channel (messages are only stored), scheduler, returning-visitor
identity in the web page, human handoff notifications, dashboard, emailed daily report with recommendations,
evaluation set, cost estimates, architecture and model-choice docs. SQLite stands in for Postgres.
The price check only catches amounts written with ₹, Rs or INR.
Uses the Gemini free tier (use synthetic data only). Deploy: render.yaml on Render; free storage is temporary.
