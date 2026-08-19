"""Ingestion services for the jobs app.

Each external job source lives in its own module and implements the
BaseJobSource interface, so `ingestion_service` never needs to know
anything source-specific.
"""
