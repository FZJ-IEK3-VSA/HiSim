"""Post-processing pipeline for finished HiSim simulations.

This package transforms the data collected during a HiSim simulation run
into analysis artefacts: charts, key performance indicators (KPIs), cost
and emission summaries, and CSV/Pickle exports.
It is executed once the :mod:`hisim.simulator` has completed every time
step and converged all component outputs.

Inputs
------
The pipeline consumes a
:class:`~hisim.postprocessing.postprocessing_datatransfer.PostProcessingDataTransfer`
object that bundles the simulation results (time-series outputs, component
metadata, and global parameters) together with the active
:class:`~hisim.postprocessingoptions.PostProcessingOptions` flags that
select which artefacts to produce. The simulator assembles this object and
hands it to the post-processor.

Outputs
-------
Depending on the enabled options the package writes the following artefacts
into the results directory:

* **Charts** -- line plots, carpet plots, single-day plots, and monthly bar
  charts (:mod:`hisim.postprocessing.charts`,
  :mod:`hisim.postprocessing.chart_singleday`), and the system overview
  charts (:mod:`hisim.postprocessing.overview_charts`).
* **System flow charts** -- component network diagrams
  (:mod:`hisim.postprocessing.system_chart`).
* **KPIs** -- consumption, production, self-consumption, and
  self-sufficiency indicators
  (:mod:`hisim.postprocessing.kpi_computation`).
* **CSV / Pickle export** -- raw time-series data.

The lifecycle costs are not among them: the simulator calls :mod:`hisim.economics`
after the post-processing, when ``COMPUTE_LIFECYCLE_COSTS`` or one of its reports is set.

Invocation
----------
Post-processing is normally triggered by the simulator after the time-step
loop completes. The entry point is the
:class:`~hisim.postprocessing.postprocessing_main.PostProcessor` class::

    from hisim.postprocessing import postprocessing_main as pp

    my_post_processor = pp.PostProcessor()
    my_post_processor.run(ppdt=postprocessing_datatransfer)

The :meth:`~hisim.postprocessing.postprocessing_main.PostProcessor.run`
method iterates over the enabled option flags and dispatches each one to
the corresponding sub-routine.
"""
