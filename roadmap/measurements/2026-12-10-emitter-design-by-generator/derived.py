"""Design-day supply, design flow and size-equivalent ratings, before (type only) and after (heat-pump design points)."""
import os, sys
from hisim.components.heating_curve import EmitterDesign, HeatingCurveController
from hisim.components.heat_distribution_system import HeatDistributionSystemType as T

C = 4180.0
CASES = [  # name, type, load, room, T_ref, rating_before (None = new, sized by law), own/kept (fixed W)
    ('twin radiators (Aachen, -7 °C, 20 °C)', T.RADIATOR, 7780.7522, 20.0, -7.0, None),
    ('twin LT radiators', T.LOW_TEMPERATURE_RADIATOR, 7780.7522, 20.0, -7.0, None),
    ('reno (i) own radiators (IE, -3 °C, 21 °C)', T.RADIATOR, 16780.98, 21.0, -3.0, 16780.98),
    ('reno (iii) new radiators', T.RADIATOR, 16780.98, 21.0, -3.0, None),
]
mode = os.environ.get('HISIM_EXPERIMENT_EMITTER_GENERATOR', 'type-only')
old_rad = EmitterDesign(maximal_supply_temperature_in_celsius=70.0, maximal_return_temperature_in_celsius=55.0, exponent=1.3)
old_ltr = EmitterDesign(maximal_supply_temperature_in_celsius=55.0, maximal_return_temperature_in_celsius=45.0, exponent=1.2)
for name, t, load, room, tref, fixed in CASES:
    d = EmitterDesign.for_type(t)
    rating = fixed if fixed is not None else d.rating_for_room_in_watt(rating_in_watt=1.1 * load, rated_room_temperature_in_celsius=room, room_temperature_in_celsius=20.0)
    tdd = HeatingCurveController.design_day_supply_temperature_in_celsius(building_heating_load_in_watt=load, emitter_design_load_in_watt=rating, room_set_temperature_in_celsius=room, emitter_design=d)
    q_room = d.rating_for_room_in_watt(rating_in_watt=rating, rated_room_temperature_in_celsius=20.0, room_temperature_in_celsius=room)
    flow = q_room / (C * (d.maximal_supply_temperature_in_celsius - d.maximal_return_temperature_in_celsius))
    # the same physical emitter expressed at the type's old (today's) design point, in a 20 °C room
    old = old_rad if t == T.RADIATOR else old_ltr
    equiv_old = rating * (old.log_mean_excess_in_kelvin(20.0) / d.log_mean_excess_in_kelvin(20.0)) ** d.exponent
    # and at the EN 442 standard point 75/65/20 (ΔT 50 K arithmetic ~ log-mean 49.83 K)
    lm_std = (55 - 45) / __import__('math').log(55 / 45)
    en442 = rating * (lm_std / d.log_mean_excess_in_kelvin(20.0)) ** d.exponent
    print(f'[{mode}] {name}: design {d.maximal_supply_temperature_in_celsius:g}/{d.maximal_return_temperature_in_celsius:g} n={d.exponent}; '
          f'rating {rating:.0f} W at design point; = {equiv_old:.0f} W at {old.maximal_supply_temperature_in_celsius:g}/{old.maximal_return_temperature_in_celsius:g}; '
          f'= {en442:.0f} W at EN 442 75/65/20; T_dd {tdd:.1f} °C; design flow {flow:.3f} kg/s')
