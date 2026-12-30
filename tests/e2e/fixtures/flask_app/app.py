"""Flask E2E fixture app supporting direct init and factory pattern."""

from __future__ import annotations

from flask import Flask, render_template, request

from pywind.flask import PyWind

app = Flask(__name__)
pywind = PyWind(app, sources=["templates/**/*.html"])


@app.get("/status")
def status() -> str:
    """Render status template exercising tw_merge and url_for('pywind', ...)."""
    extra = request.args.get("extra")
    return render_template("status.html", ok=True, extra=extra)
