"""The result files of one LoadProfileGenerator household that HiSim reads.

:class:`LpgResultFiles` holds each file's path, as a profile source hands them over: the local LoadProfileGenerator
and the shipped profile (:mod:`hisim.components.loadprofilegenerator_utsp_connector`).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class LpgResultFiles:
    """The result files of one household that the occupancy reads, as the profile source hands them over.

    A local LoadProfileGenerator and the shipped profile hand over each file's path. A file the source did not produce is an empty string: the shipped
    profile has no flexibility and no car files, and a household without a car has no car files either.
    """

    #: The electricity sum profile, ``SumProfiles.HH1.Electricity.csv`` (or its ``NoFlex`` variant).
    electricity: str
    #: The warm-water sum profile, ``SumProfiles.HH1.Warm Water.csv``.
    warm_water: str
    #: The sum profile of the devices' heat gains, ``SumProfiles.HH1.Inner Device Heat Gains.csv``.
    inner_device_heat_gains: str
    #: The persons at a high activity level per minute, ``BodilyActivityLevel.High.HH1.json``.
    high_activity: str
    #: The persons at a low activity level per minute, ``BodilyActivityLevel.Low.HH1.json``.
    low_activity: str
    #: The flexibility events, or an empty string.
    flexibility: str = ""
    #: The car's state per minute, or an empty string.
    car_states: str = ""
    #: The car's location per minute, or an empty string.
    car_locations: str = ""
    #: The car's driven distance per minute, or an empty string.
    driving_distances: str = ""
