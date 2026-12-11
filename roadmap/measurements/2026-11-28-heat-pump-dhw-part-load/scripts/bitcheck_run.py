"""Run an energy system and pickle every result column. Usage: bitcheck_run.py <energy_system.yaml> <simulation.yaml> <out.pkl> <result dir>"""
import sys
from hisim.energy_system.executor import run_energy_system

energy_system, simulation, out, result_directory = sys.argv[1:5]
frame = run_energy_system(energy_system, simulation, result_directory=result_directory).simulator.results_data_frame
frame.to_pickle(out)
print("done", out, frame.shape)
