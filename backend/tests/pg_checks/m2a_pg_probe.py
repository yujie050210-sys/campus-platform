"""Retired M2-A PG16/Redis/ARQ probe; retained only as a safe migration notice.

The probe used removed password-login routes and pre-R3 owner models. It no longer
contains a database connection path; use deploy/scripts/local_smoke.py for the
current local launcher smoke check.
"""
raise SystemExit("Retired probe. Use deploy/scripts/local_smoke.py for current smoke checks.")
