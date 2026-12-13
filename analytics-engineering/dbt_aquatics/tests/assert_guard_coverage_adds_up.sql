-- a pool's day adds up: worked, no show and unfilled slots make the required slots, and the hours gap is hours required less hours worked
select pool_id, shift_date
from {{ ref('fct_guard_coverage_daily') }}
where slots_worked + slots_no_show + slots_unfilled <> slots_required
   or hours_gap <> hours_required - hours_worked
   or (has_gap and hours_gap = 0)
   or (not has_gap and hours_gap <> 0)
