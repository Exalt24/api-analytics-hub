"""Settings the app reads as it is imported, set before any test file is collected: a file that imports `app.api.main` at its top would otherwise fix them
empty for every test after it (a new one did, and the fault tests lost the dashboard's allowed origin)."""
import os

os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
