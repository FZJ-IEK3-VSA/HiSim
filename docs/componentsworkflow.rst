.. _componentsworkflow:

Components Workflow
======================================

Understanding components is an essential part of `ETHOS.HiSim`. For the basic simulations, the requirements to handle components are twofold:

* create an Component object to be implemented within the `setup function`
* connect Component objects among themselves.

The snippets below show the principle. The houses that come with HiSim are described in YAML files, see :ref:`tutorial`.

Create a Component Object
--------------------------------------

The component classes are in the directory *hisim/components*, one module or folder per device. A module holds the component and its configuration class, for example *PVSystem* and *PVSystemConfig* in *hisim/components/generic_pv_system*.

A configuration starts from a named preset. Set the fields that differ and pass it to the component:

.. code-block:: python

    from hisim import loadtypes as lt
    from hisim.components.generic_pv_system import PVSystem, PVSystemConfig

    pv_config = PVSystemConfig.preset_rooftop("PVSystem")
    pv_config.power_in_watt = 10000.0
    pv_config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    my_photovoltaic_system = PVSystem(config=pv_config, my_simulation_parameters=my_simulation_parameters)


Connect Component Objects
--------------------------------------

To pass and receive information, fluxes and energy among the components during the simulation, it is necessary to connect them. The class *Component* as well as all its children have the method *connect_input* to connect to previously instantiated *Components* objects. The inputs to be connected can be found in the implementation as *ComponentInput* attributes. For example, in the Component class *PVSystem*, the following *ComponentInput* is passed as an attribute of the class:

.. code-block:: python

        self.DNIC : cp.ComponentInput = self.add_input(self.ComponentName,
                                                    self.DirectNormalIrradiance,
                                                    lt.LoadTypes.Irradiance,
                                                    lt.Units.Wm2,
                                                    True)

This means, it is necessary to find a Component class that has an *ComponentOutput* defined as *DirectNormalIrradiance*. This is the case for the class *Weather* in module *weather.py*.

The method *connect_input* requires three parameters:

* input_fieldname: *ComponentInput* from your current *Component* object.
* src_object_name: name of *Component* previously instantiated to be connected to.
* src_field_name: *ComponentOutput* from *Component* previously instantiated to be connected to.

Take the Component *PVSystem* object used as an example in the previous section. To connect the *DirectNormalIrradiance* from the object Component *PVSystem* to object component *Weather*, the parameters have to be initialized as:

* input_fieldname: The *ComponentInput* name is *DirectNormalIrradiance*, hence *my_photovoltaic_system.DirectNormalIrradiance*
* src_object_name: name of *Component* owner of the *ComponentOutput* to be connected to the object *PVSystem* is the object class *Weather*, hence *my_weather.ComponentName*
* src_field_name: *ComponentOutput* from the object class *Weather* is *DirectNormalIrradiance*, therefore *my_weather.DirectNormalIrrandiance*.

.. code-block:: python

    my_photovoltaic_system.connect_input(my_photovoltaic_system.DirectNormalIrradiance,
                                         my_weather.ComponentName,
                                         my_weather.DirectNormalIrradiance)


The names of *ComponentInput* and *ComponentOutput* do not have to be necessarily the same.

