"""The NZ law service's entry point: `gunicorn main:app` on Cloud Run, `uv run main.py` locally."""

from nz_law_service.logging_config import configure_logging

configure_logging()

from nz_law_service.app import create_app  # noqa: E402 - logging first, then the corpus load

app = create_app()

if __name__ == "__main__":
    app.run(port=8090)
