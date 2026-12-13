-- one row per chemical readings row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    reading_id,
    visit_id,
    free_chlorine_x10,
    ph_x100,
    alkalinity_ppm
from {{ source('aquatics', 'chemical_readings') }}
