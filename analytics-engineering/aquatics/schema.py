"""The raw tables of the aquatics mart, one list that the generator, the loader, the dbt sources and the tests all read.

Three business lines (a swim school, lifeguard staffing and pool service) share ONE customer table and ONE location table. Every row of every table carries
`company_id`, the tenant, and every id is prefixed with the company's short code (`HB-F0001`), so two companies can never collide on a key and a join
across companies finds nothing. Money is whole cents. Types are the neutral names text, bigint, date, which load.py maps to Postgres.

Children's records hold only: first name (plainly synthetic), birth year, level and the parent's customer id. Nothing else about a child is stored anywhere.
"""
from __future__ import annotations

LINES = ("swim_school", "lifeguard_staffing", "pool_service")
LEVELS = ("water_babies", "tadpole", "minnow", "fish", "stroke", "advanced")
STAFF_ROLES = ("guard", "instructor", "technician")
CUSTOMER_TYPES = ("family", "facility", "residential", "commercial")
POOL_KINDS = ("school", "facility", "residential", "commercial")
CERT_TYPES = ("lifeguard", "cpr_aed", "wsi", "cpo")
SESSION_STATUSES = ("held", "cancelled_weather", "cancelled_no_instructor")
ENROLMENT_STATUSES = ("active", "completed", "dropped")
ATTENDANCE_STATUSES = ("present", "absent", "cancelled_by_family", "school_cancelled")
WAITLIST_STATUSES = ("waiting", "offered", "expired")
SHIFT_STATUSES = ("worked", "no_show", "unfilled")
VISIT_TYPES = ("scheduled", "repeat", "emergency")
INVOICE_STATUSES = ("paid", "open", "void")

#: the columns of the `children` table, and the only ones it may ever have (a test and a dbt test both read this)
CHILD_COLUMNS = ("company_id", "child_id", "first_name", "birth_year", "level", "parent_customer_id")

RAW_TABLES: dict[str, list[tuple[str, str]]] = {
    "companies": [("company_id", "text"), ("company_name", "text"), ("as_of_date", "date"), ("history_start", "date")],
    "locations": [("company_id", "text"), ("location_id", "text"), ("location_name", "text"), ("city", "text"), ("state", "text")],
    "customers": [("company_id", "text"), ("customer_id", "text"), ("customer_name", "text"), ("customer_type", "text"), ("location_id", "text"), ("created_on", "date")],
    # rate_cents: the hourly bill rate of a staffed pool, or the price of one scheduled visit of a serviced pool; empty for a school pool
    "pools": [("company_id", "text"), ("pool_id", "text"), ("location_id", "text"), ("customer_id", "text"), ("pool_name", "text"), ("line", "text"), ("pool_kind", "text"),
              ("rate_cents", "bigint")],
    "children": [(c, "bigint" if c == "birth_year" else "text") for c in CHILD_COLUMNS],
    "staff": [("company_id", "text"), ("staff_id", "text"), ("staff_name", "text"), ("staff_role", "text"), ("home_location_id", "text"), ("hired_on", "date")],
    "certifications": [("company_id", "text"), ("certification_id", "text"), ("staff_id", "text"), ("cert_type", "text"), ("issued_on", "date"), ("expires_on", "date")],
    "classes": [("company_id", "text"), ("class_id", "text"), ("location_id", "text"), ("pool_id", "text"), ("level", "text"), ("term_id", "text"), ("term_seq", "bigint"),
                ("term_start", "date"), ("weekday", "bigint"), ("start_hour", "bigint"), ("capacity", "bigint"), ("instructor_staff_id", "text"), ("price_cents", "bigint")],
    "class_sessions": [("company_id", "text"), ("session_id", "text"), ("class_id", "text"), ("session_date", "date"), ("instructor_staff_id", "text"), ("session_status", "text")],
    "enrolments": [("company_id", "text"), ("enrolment_id", "text"), ("child_id", "text"), ("class_id", "text"), ("enrolled_on", "date"), ("status", "text"), ("ended_on", "date")],
    "attendance": [("company_id", "text"), ("attendance_id", "text"), ("enrolment_id", "text"), ("session_id", "text"), ("attendance_status", "text")],
    "waitlist": [("company_id", "text"), ("waitlist_id", "text"), ("child_id", "text"), ("class_id", "text"), ("joined_on", "date"), ("waitlist_status", "text")],
    "shifts": [("company_id", "text"), ("shift_id", "text"), ("pool_id", "text"), ("shift_date", "date"), ("start_hour", "bigint"), ("end_hour", "bigint"), ("staff_id", "text"),
               ("shift_status", "text")],
    "service_visits": [("company_id", "text"), ("visit_id", "text"), ("pool_id", "text"), ("customer_id", "text"), ("technician_staff_id", "text"), ("visit_date", "date"),
                       ("visit_type", "text"), ("repeat_of_visit_id", "text"), ("minutes", "bigint")],
    "chemical_readings": [("company_id", "text"), ("reading_id", "text"), ("visit_id", "text"), ("free_chlorine_x10", "bigint"), ("ph_x100", "bigint"), ("alkalinity_ppm", "bigint")],
    "invoices": [("company_id", "text"), ("invoice_id", "text"), ("customer_id", "text"), ("line", "text"), ("location_id", "text"), ("invoice_date", "date"),
                 ("amount_cents", "bigint"), ("invoice_status", "text"), ("source_ref", "text")],
}

#: the column that identifies a row inside its table (the sort key of the generator's output and the unique test in dbt)
PRIMARY_KEY = {
    "companies": "company_id", "locations": "location_id", "customers": "customer_id", "pools": "pool_id", "children": "child_id", "staff": "staff_id",
    "certifications": "certification_id", "classes": "class_id", "class_sessions": "session_id", "enrolments": "enrolment_id", "attendance": "attendance_id",
    "waitlist": "waitlist_id", "shifts": "shift_id", "service_visits": "visit_id", "chemical_readings": "reading_id", "invoices": "invoice_id",
}
