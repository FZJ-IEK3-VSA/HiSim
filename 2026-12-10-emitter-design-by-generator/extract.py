"""Extract the measured quantities of every run under the output directory into one JSON."""
import glob, json, os, sys, yaml

B = 'WORK_DIR/emitter-by-generator'
KPI_KEYS = {
    'heating_load_W': 'Building heating load (Building)',
    'sh_delivered_kWh': 'Thermal output energy of heat distribution system (HeatDistributionSystem)',
    'theoretical_heating_demand_kWh': 'Theoretical heating demand (Building)',
    'hp_sh_heat_kWh': 'Heating output energy of SH heat pump (MoreAdvancedHeatPumpHPLib)',
    'hp_sh_el_kWh': 'Total electrical input energy of SH heat pump (MoreAdvancedHeatPumpHPLib)',
    'spf_sh': 'Seasonal performance factor of SH heat pump (MoreAdvancedHeatPumpHPLib)',
    'hp_dhw_el_kWh': 'DHW heat pump total electricity consumption (MoreAdvancedHeatPumpHPLib)',
    'rod_el_kWh': 'Electrical input energy of the backup heating rod (MoreAdvancedHeatPumpHPLib)',
    'rod_share_pct': "Share of the heat pump's heat from the backup heating rod (MoreAdvancedHeatPumpHPLib)",
    'hp_mean_flow_C': 'Mean flow temperature of SH heat pump (MoreAdvancedHeatPumpHPLib)',
    'hp_max_flow_C': 'Max flow temperature of SH heat pump (MoreAdvancedHeatPumpHPLib)',
    'hds_mean_flow_C': 'Mean flow temperature of heat distribution system (HeatDistributionSystem)',
    'hds_mean_return_C': 'Mean return temperature of heat distribution system (HeatDistributionSystem)',
    'hp_starts_sh': 'Number of space-heating starts (MoreAdvancedHeatPumpHPLib)',
    'underheat_hours_0p5K': 'Hours of building indoor air temperature more than 0.5 K below its heating set temperature in the heating season (Building)',
    'underheat_Kh_0p5K': 'Degree-hours of building indoor air temperature more than 0.5 K below its heating set temperature in the heating season (Building)',
    'underheat_Kh_1K': 'Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature (Building)',
    'min_indoor_heating_season_C': 'Minimum building indoor air temperature in the heating season (Building)',
    'p5_indoor_heating_season_C': '5th percentile of building indoor air temperature in the heating season (Building)',
    'supply_below_curve_h': 'Hours of heat distribution supply more than 2.0 K below the heating curve in the heating season (HeatDistributionSystem)',
    'emitter_shortfall_h': "Hours of emitter heat below the building's ideal heating demand (HeatDistributionSystem)",
    'emitter_shortfall_kWh': "Energy of emitter heat below the building's ideal heating demand (HeatDistributionSystem)",
    'sh_storage_loss_kWh': 'Standby heat loss of Hot water storage (SimpleHotWaterStorage)',
    'total_el_kWh': 'Total electricity consumption',
}

def flat(k):
    out = {}
    def walk(o):
        if isinstance(o, dict):
            if 'value' in o and 'unit' in o:
                return
            for kk, v in o.items():
                if isinstance(v, dict) and 'value' in v and 'unit' in v:
                    out[kk] = v['value']
                else:
                    walk(v)
    walk(k)
    return out

def realized(path):
    doc = yaml.safe_load(open(path))
    comps = doc.get('components', {})
    def find(cls_end):
        for name, c in comps.items():
            if isinstance(c, dict) and str(c.get('class', '')).endswith(cls_end):
                return c.get('config', {})
        for name, c in comps.items():  # groups
            if isinstance(c, dict) and 'components' in c:
                for n2, c2 in c['components'].items():
                    if str(c2.get('class', '')).endswith(cls_end):
                        return c2.get('config', {})
        return {}
    hdc = find('HeatDistributionController')
    hp = find('MoreAdvancedHeatPumpHPLib')
    hc = find('HeatingCurveController')
    return {
        'emitter_type': hdc.get('heating_system'),
        'emitter_rating_W': hdc.get('emitter_design_load_in_watt'),
        'hp_rated_W': hp.get('set_thermal_output_power_in_watt'),
        'hp_rating_flow_C': hp.get('flow_temperature_in_celsius'),
        'T_ref_C': hc.get('heating_reference_temperature_in_celsius'),
        'room_C': hc.get('set_heating_temperature_for_building_in_celsius'),
        'curve_load_W': hc.get('building_heating_load_in_watt'),
    }

rows = {}
for kp in sorted(glob.glob(f'{B}/twin_*/results/*/all_kpis.json') + glob.glob(f'{B}/reno/*/out/results/all_kpis.json')):
    run = kp.replace(B + '/', '').split('/')[0] if 'twin_' in kp else kp.replace(B + '/reno/', '').split('/')[0]
    k = flat(json.load(open(kp)))
    row = {short: k.get(long) for short, long in KPI_KEYS.items()}
    real = glob.glob(os.path.join(os.path.dirname(kp), 'realized.energy_system.yaml')) or glob.glob(os.path.join(os.path.dirname(os.path.dirname(kp)), 'realized.energy_system.yaml'))
    if real:
        row.update(realized(real[0]))
    res = os.path.join(os.path.dirname(os.path.dirname(kp)), 'result.json')
    if os.path.exists(res):
        r = json.load(open(res))
        gr = r['kpis'].get('generator_reach', {})
        row['T_dd_C'] = (gr.get('design_day_supply_temperature_in_celsius') or {}).get('value')
        row['reach_C'] = (gr.get('maximal_supply_temperature_in_celsius') or {}).get('value')
        row['cannot_reach'] = (gr.get('cannot_reach_design_day_supply') or {}).get('value')
        row['underheating'] = {kk: v.get('value') for kk, v in r['kpis'].get('underheating', {}).items() if isinstance(v, dict)}
        row['energy_demand'] = {kk: (v.get('value') if isinstance(v, dict) else v) for kk, v in r['kpis'].get('energy_demand_in_kilowatt_hour_per_year', {}).items()}
    rows[run] = row
json.dump(rows, open(f'{B}/measurements.json', 'w'), indent=1, default=str)
for run, row in rows.items():
    print('==', run)
    for kk, v in row.items():
        print(f'   {kk}: {v}')
