# Held-out traces of the heat-pump task

`make_traces.sh` writes them to `traces/` here: runs the agent never sees during its session (`run_agent.py` covers
this directory with an empty tmpfs), replayed by the gate. They are other setups and seasons than the visible ones in
`../traces/`: summer with the car, a mostly part-load March week with solar thermal, and two October days at 60 s of
`automatic_default_connections`.
