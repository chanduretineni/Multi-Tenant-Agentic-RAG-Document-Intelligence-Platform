"""Celery workers. Tasks are registered via `include=` in `app.worker.celery_app`.

This package is deliberately import-light: `app.ingestion.pipeline` imports
`app.worker.job_state`, so importing the tasks here would create an import cycle.
"""
