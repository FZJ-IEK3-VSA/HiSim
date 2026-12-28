# Spec: the building absorbs solar radiation on its walls and roof and radiates heat to the sky

Status: both terms are built, with the two pull requests of §9 and their goldens. Still to do: the ASHRAE 140 cases, the
comparison of every TABULA building on the cluster and the measurement with the weather's sky temperature (§6, §7). The decisions D1 to D13 are all decided
(decided by the author of the spec, 2026-11-27, 2026-12-02 and 2026-12-09; each carries its date). Author: Nicolai Gölz. Epic: hisim-opaque-solar-sky-pleq. Builds on: the TABULA building derivation
of `roadmap/building_description_spec.md` (`hisim/components/building/tabula_derivation.py`, its first pull request) for
the TABULA rules, and its `BuildingDescription` for the field of D4.

Clause and equation numbers are those of ISO/FDIS 13790:2007; those of ISO 6946:2017, the standard 11.3.4 and 11.3.5
name for R_se and U_c, carry its number. ISO 52016-1:2017, which supersedes ISO 13790, and ASHRAE 140-2023 are cited
where they print a value the two leave open. No text is quoted.

## 1. Problem

HiSim's building is the simple hourly method of ISO 13790 (7.2.2, Annex C), the 5R1C network. The standard's solar
heat flow Φ_sol has, per building element k, two parts (11.3.2, Eq. 44): the solar radiation the element collects
and the thermal radiation it loses to the sky. Before this spec HiSim computed the first part for the windows and neither
for the opaque elements:

| Part of Φ_sol | ISO 13790 | HiSim before this spec |
|---|---|---|
| Solar radiation through the windows, A_sol of Eq. 45 | 11.3.3 | `solar_gains.produce_solar_gains`: one series per run from the TABULA windows per direction |
| Solar radiation absorbed by walls and roof, A_sol of Eq. 46 | 11.3.4 | missing |
| Thermal radiation to the sky, Φ_r of Eq. 47, for every element | 11.3.5, data in 11.4.6 | missing |

The opaque elements exchange heat with the outdoor air temperature alone
(`Building.calc_total_thermal_mass_heat_flux_in_watt`: H_tr,em times θ_e). 11.4.6 lets a national body ignore the
sky term alone or together with the absorbed radiation, so today's HiSim is a choice the standard permits; the
deviation is against the standard's default reading and against ASHRAE 140, and the verification suite records it
as a model deviation (`roadmap/hisim_verification_agent_spec.md` §3.2.9, branch `verification_spec`).

For the default house `DE.N.SFH.05.Gen.ReEx.001.002` under the Aachen test reference year the sky term is a constant
loss of about 192 W, 1.7 MWh a year, and the absorbed radiation about 1.6 MWh a year (§4.7). Over the year the two
nearly cancel, as 11.3.4 says they can, but not in time: the sky loss is there in every winter night, the absorbed
radiation mostly at noon in summer. The sky term alone equals the loss of the whole envelope (206 W/K including
thermal bridges) for 0.9 K. Both terms grow with the U-value, so they matter most for unrefurbished buildings.

## 2. Decisions

A decision is a proposal with a recommendation unless it carries `(decided by the author of the spec, date)`. The table names the clause each
decision interprets.

| | Decides | Clause |
|---|---|---|
| D1 | both terms, in the form of the standard | 11.2, 11.3.2, 11.3.4, 11.3.5, C.2, C.3 |
| D2 | the values of R_se, h_r (ε), α, Δθ_er, F_r | 11.3.4, 11.3.5, 11.4.6, J.1.4; ISO 6946 6.8, Annex C |
| D3 | orientation of TABULA walls: four equal quarters | 11.3.2 (I_sol,k needs an orientation) |
| D4 | the surface list is a quantity of the building description | – |
| D5 | tilt of a TABULA roof: 35° pitched, 0° flat; F_r by the cosine formula | 11.4.6 |
| D6 | windows and doors radiate to the sky; doors absorb nothing | 11.3.2, 7.2.2.1 |
| D7 | shading factors of opaque surfaces; F_r keeps the unshaded value | 11.4.4, 11.4.6 |
| D8 | elements with b < 1 and elements of unconditioned spaces are excluded | 11.2 (Eq. 42), 11.4.1 |
| D9 | U_c without the thermal-bridging surcharge and without the ventilated-layer correction | 11.3.4, 8.3.1, 8.3.2.7; ISO 6946 6.9.4 |
| D10 | h_r is a constant, not Eq. 52 per timestep | 11.4.6 |
| D11 | Δθ_er is a constant, not the weather's sky temperature | 11.4.6 |
| D12 | which TABULA roof areas face the sky | TABULA data |
| D13 | the building's α is a default that a surface replaces with its own | 11.3.4 |

**D1 — Both terms are added in the form the standard states them** (decided by the author of the spec, 2026-12-02). Eq. 44 gives the heat
flow of every element k as F_sh,ob,k · A_sol,k · I_sol,k − F_r,k · Φ_r,k; A_sol of an opaque element is Eq. 46 and
Φ_r is Eq. 47; the sum over the elements is Φ_sol of Eq. 42, which C.2 and C.3 split onto the surface node and the
mass node. ISO 52016-1 keeps this form in its monthly method (Eq. 123 to 125); its hourly method puts the sky loss as
a flux on the outer surface node instead (Eq. 70), a node the 5R1C network does not have. Consequence: the network,
its conductances, the thermal mass and the window optics stay as they are; the sky term enters as a negative solar
gain on the inner nodes, which 11.3.2 NOTE 2 calls a convenience. Not taken: the alternative of 11.3.5, an external
operative temperature on H_tr,em, because it would change the network.

**D2 — The parameter values are those ISO 13790 and ISO 6946 print; h_r keeps the rounding of ISO 13790** (decided by the author of the spec,
2026-12-02; R_se and h_r with Q2 on 2026-11-27).

| Symbol | Value | Where it stands in ISO 13790 | Source of the number |
|---|---|---|---|
| h_r | 5 ε = 4.5 W/(m²K) | normative text, 11.4.6: the first approximation of Eq. 52 at a mean temperature of 10 °C | the standard, given ε; ISO 6946 Annex C writes the same h_r = ε · h_r0 with h_r0 = 5.1 at 10 °C (Table 5), 4.59: ISO 13790 rounds h_r0 to 5, and the model keeps 4.5 (decided by the author of the spec, 2026-11-27), 2 % in the sky term |
| Δθ_er | 11 K, configurable | normative text, 11.4.6: intermediate zones (9 K sub-polar, 13 K tropics); ISO 52016-1 Table B.19 the same | the standard |
| F_r | (1 + cos β) / 2 for a tilt β | normative text, 11.4.6: 1 for an unshaded horizontal roof, 0.5 for an unshaded vertical wall; no value for a tilted plane | the standard at 0° and 90°; the formula is the isotropic sky view factor that yields both values and the one the window optics use for the diffuse share; 0.910 at 35° is our value (D5) |
| R_se | 0.04 m²K/W | by reference: 11.3.4 and 11.3.5 take R_se and U_c from ISO 6946; 0.04 also stands in the informative worked example J.1.4 | ISO 6946 6.8 Table 7: 0.04 for every direction of heat flow, one value for walls and roof; its NOTE 2 and Annex C derive it as 1 / (h_ce + ε · h_r0) with h_ce = 4 + 4 v at v = 4 m/s, ε = 0.9 and h_r0 = 5.1 at 10 °C (Table 5): 1 / 24.59 = 0.0407; the TABULA U-values are ISO 6946 values and carry the same R_se |
| α | 0.6, configurable; one value for the walls and the roof (decided by the author of the spec, 2026-12-02) | not in the normative text: 11.3.4 refers to national sources; 0.6 is printed in the informative worked example J.1.4 only | the example; ISO 52016-1 Table B.29 states three colour categories, 0.3 / 0.6 / 0.9, and as its default no differentiation by colour, the middle one for every surface; ASHRAE 140-2023 Table 7-5 (7.2.1.8.1) gives the walls and the roof of case 600 the same 0.6; TABULA states no colour: the absorbed radiation of a light wall is overstated, that of a dark roof understated |
| ε | 0.9 | not in ISO 13790, which leaves ε a symbol in Eq. 52 and in 5 ε; by reference the ε of ISO 6946 | ISO 6946 Table 5 (standard value), Table 7 NOTE 2 (the ε behind R_se = 0.04) and Annex C.1 (usual for inner and outer surfaces); another ε beside R_se 0.04 would be inconsistent; the same 0.9 is the exterior emittance of case 600 in ASHRAE 140-2023 Table 7-5 and sits in the h_lr;e = 4.14 W/(m²K) of ISO 52016-1 Table 25 (0.9 times the black-body coefficient near 0 °C) |

So ISO 13790 fixes h_r = 5 ε, Δθ_er and the two F_r values in its normative text, and R_se and ε through its reference
to ISO 6946; α alone rests on the informative example, on ISO 52016-1 Table B.29 and on ASHRAE 140. ISO 6946 Annex C
would also give R_se as a function of the wind speed (h_ce = 4 + 4 v, 0.04 at 4 m/s); not taken, ISO 13790 uses the
constant. J.1.4 confirms the reading of Eq. 46: its opaque facade has α 0.6, R_se 0.04 and U 0.493 and states 0.012,
their product, as the facade's g-value.

*Amendment (decided by the author of the spec, 2026-12-09):* R_se and h_r are configuration fields as well, with the values of the table as their
defaults, by the rule of D13: a default is a proposal, and a stated value replaces it. HiSim computes with the
standards' values unless a configuration says otherwise; an explicit building can state the surface coefficients of its
case. The two fields are independent: ISO 6946 Annex C ties them, R_se = 1 / (h_ce + h_r), and keeping a configured pair
consistent is the configuration's matter. ε stays without a field; it is the reason for the default of h_r only.
Consequence: four configuration fields instead of two (§4.6); R_se is key material of the solar-gains cache, since A_sol
contains it.

**D3 — A TABULA building spreads its exposed wall area in four equal quarters over south, east, north and west**
(decided by the author of the spec, 2026-12-02). I_sol,k of Eq. 44 needs an orientation per element, and TABULA states wall areas without one;
the windows are the only oriented elements of a row, and their four vertical planes are the planes the walls get.
Consequence: no irradiance of a new plane is needed; a terraced house with two free facades is approximated as if it
had four, which the building's report states.

**D4 — The sky-facing surfaces are a quantity of the building description: the TABULA building derivation derives them,
an explicit building states them** (decided by the author of the spec, 2026-12-02). `roadmap/building_description_spec.md` (decided by the author of the spec, 2026-11-26)
states every quantity the physics needs in final form, with TABULA as one source of it. The list of surfaces with area,
U-value, tilt, azimuth, shading factor and solar absorptance is such a quantity: for a TABULA row the TABULA building
derivation derives it by D3, D5, D7, D8 and D12; an explicit building, first the verification cases, writes it directly,
every wall at its own orientation. Consequence: the field joins `BuildingDescription` as a mandatory tuple, empty
allowed (no absorbed radiation and no sky term for opaque elements); the sky term of the windows and the door follows
from `solar_windows`, `window` and `door` without a new field; the derivation is a function of the row-derived
quantities and the configuration only, so that spec's TABULA building derivation calls it unchanged; the field comes
with the first pull request, which builds on that spec's first (decided by the author of the spec, 2026-12-15; Q4, §9).

*Amendment (Noah Pflugradt, 2026-12-26):* a description whose surfaces clearly contradict its wall and roof is refused at
once (R9 of that spec). The surfaces are all parts of the wall and the roof, so their areas add up to those of the two
elements, within a twentieth for rounded values; a list that is too short is refused like one that is too long. A part that
gets no sun, for example against a neighbouring house, is listed with the shading factor 0. That alone would leave it its sky
term, because F_sh acts on the sun only (D7), so each surface also states a `sky_view_reduction_factor`, 1 where nothing hides
the sky and 0 where the surface sees none of it, which multiplies F_r. The derivation states both as 0 for the parts of D8 and
for the ceiling of D12, and 1 for the sky view of every other surface, so no result of a TABULA building changes.

**D5 — A TABULA pitched roof stands at 35° in four equal quarters, a flat roof is horizontal** (decided by the author of the spec, 2026-11-27, with 45°; 35° since the amendment below).
TABULA states the pitch through `Code_RoofType` (German rows: TR pitched 415, FR flat 108, UC upper ceiling 39, unknown
24) and the roof area as the sloped surface: the default house has 168.9 m² of roof over 115.8 m² of floor, close to the
1.41 of a 45° pitch. Where TABULA states an inclination for the solar potential of a pitched roof it is 45° (36 rows);
the 18 rows at 15° are flat roofs. A sloped roof taken as horizontal sees the whole sky (F_r 1 instead of 0.854) and
receives the horizontal irradiance (1067 kWh/m²a in Aachen instead of 933, the mean of the four 45° planes); both errors
go the same way. The four quarters are D3's rule, so the two unknown orientations of a gable roof average out as the
walls' do. Consequence: four more planes for the producer; F_r = 0.854 is a value neither standard prints (ISO 52016-1
Tables B.18 and B.30 stop at horizontal and vertical) and is stated as ours; §4.7 shows the horizontal alternative.

*Amendment (Noah Pflugradt, 2026-12-26):* a pitched roof whose slope the row does not state stands at 35°, the mean of the
houses of the whole catalogue that state one for their solar panels: of the 289 houses with `Code_RoofType` TR, 34 have an
`Inclination_SolarPotential_1` or `_2` between 0° and 90° (France 14, Norway 13, Germany 4), 34.7° in the mean and 30° in the
median. F_r is 0.910 there. The roof's area stays the row's, so only the direction to sun and sky changes.

**D6 — Windows and doors radiate to the sky as well; a door absorbs no solar radiation** (decided by the author of the spec, 2026-12-02).
Eq. 44 subtracts F_r,k · Φ_r,k for every element k, and Φ_r of 11.3.5 is written for a building envelope element,
not for opaque ones; the NOTE of 7.2.2.1 counts doors in the window part of the network; ISO 52016-1 writes the sky
term into its window equation (Eq. 123) and treats doors with the windows (6.5.7.4). A window's solar part stays
Eq. 45 as computed today; ISO 52016-1 6.5.7.4 sets the solar absorption coefficient of a window, door or curtain
wall to 0, the absorption being part of g: that is α_k = 0 of §4.2. For an opaque door this is a simplification, a
door having no g in HiSim: by Eq. 46 the door of the default house would absorb 16 to 33 kWh a year, facing north to
south (α 0.6, F_sh 0.6), beside the 1610 kWh of §4.7. Consequence: each window radiates at its own tilt (F_r 0.5
vertical, 1 horizontal) with the window U-value; the door is vertical with the door U-value.

*Amendment (decided by the author of the spec, 2026-12-09):* a window radiates with its area per direction, `scaled_window_areas_in_m2` of a TABULA
row and `solar_windows` of a description, not with the area of the window element, which the transmission uses. The
catalogue states the two apart, and they differ for 627 of the 2847 codes HiSim builds, the default house among them:
25.0 m² over all directions against 27.1 m². The area per direction carries the tilt that F_r needs. Consequence: where the
two differ, the U · A of the windows' sky term is not that of H_tr,w, 32.5 against 35.2 W/K for the default house; §4.7
computes with the area per direction.

**D7 — An opaque surface is shaded by TABULA's factor for its plane, the walls by `F_sh_vert` and the roof by
`F_sh_hor`, applied to the total irradiance; F_r keeps the unshaded value** (decided by the author of the spec, 2026-12-02). 11.4.4 defines
F_sh,O for the surface concerned and lets a national body prescribe tabulated values; TABULA prescribes 0.6 for
vertical and 0.8 for horizontal surfaces in every German row, and the windows apply their factor to the total plane
irradiance today. 11.4.6 states its F_r for unshaded surfaces; applying 0.5 to a wall whose F_sh of 0.6 says it has
obstacles is our choice, like the 0.854 of D5: obstacles would lower the sky term of the walls, and neither standard
gives a value for it. A surface of an explicit building states its own shading factor. Consequence: one more column of
the row is read, `F_sh_hor` (`TabulaBuildingDerivation.get_constants` read `F_sh_vert` only before); no new
configuration field. Observation, not changed here: the TABULA windows apply `F_sh_vert` to a horizontal window too
(`TabulaBuildingDerivation._solar_windows`), where `F_sh_hor` is the row's value; 48 German rows have such a window.

**D8 — An element whose adjustment factor b is below 1, and every element of an unconditioned space, is excluded from
both terms** (decided by the author of the spec, 2026-12-02). Eq. 42 sums Φ_sol,k over the elements of the conditioned zone and adds (1 − b_tr,l)
· Φ_sol,u,l for solar sources inside unconditioned spaces: an element between the zone and such a space (b < 1) sees
neither sun nor sky, and the sun that warms the space behind it is the second sum, which 11.4.1 NOTE allows to be
ignored (except sunspaces). The floor never counts (ground or cellar). In the German rows the rule removes the second
wall sub-area of 24 rows (b 0.5 or 0) and no roof sub-area; in the whole catalogue 13 roof sub-areas have b = 0 (nine
Austrian, four Irish rows) and are excluded too. Consequence: the transmission keeps its own rule, the
U-value-times-area-weighted mean of the row's `b_Transmission_*` over its positive-area sub-elements for the whole
element (`TabulaBuildingDerivation.EnvelopeElement`), so a wall sub-area with b < 1 can count in the transmission and
not here; the two uses of the row differ there on purpose. The transmission uses the fixed 0.5 for a configured floor
U-value and 1 for a configured wall or roof U-value; the roof's share stays D12's.

*Amendment (Noah Pflugradt, 2026-12-26):* a configured wall or roof area keeps the row's split into sub-areas, as the transmission keeps
the row's mean U-value and factor; until then it made the whole element an outer one, so that stating a row's own areas
changed the sky term of 239 rows. A configured U-value describes one uniform element with b = 1 in both. Consequence:
the sky term and the transmission always describe the same wall and roof.

**D9 — U_c is the element's U-value without the thermal-bridging surcharge and without a correction for a ventilated
layer** (decided by the author of the spec, 2026-12-02). Eq. 46 and 47 take the transmittance of the opaque part in accordance with ISO 6946;
thermal bridges enter ISO 13790 through H_tr alone (8.3.1 Eq. 18, 8.3.2.7), as HiSim adds them
(`BuildingModelParameters.heat_conductance_thermal_bridging_in_watt_per_kelvin`, ΔU times the envelope area). 11.3.4
also asks for a corrected U-value in Eq. 46 for an element with a ventilated layer, its example a tiled roof, because
the air behind the tiles carries part of the absorbed heat away; ISO 6946 6.9.4 computes such an element without the
ventilated layer and everything outside it, with the resistance of still air on the outside, so a TABULA U-value of a
tiled roof is the uncorrected value 11.3.4 speaks of; TABULA states no such layer, so no correction is made and the
absorbed radiation of a tiled roof is an upper bound. That is a named deviation. Consequence: the terms use the element
values of `element_values()`; for the default house the surcharge is 46 W/K beside 140 W/K of exposed element
conductance, so spreading it over the elements would raise both terms by a third, without a basis in the standard.

**D10 — h_r is the constant 5 ε of 11.4.6, not Eq. 52 evaluated per timestep** (decided by the author of the spec, 2026-12-02). Eq. 52 needs
the mean of the outer surface temperature and the sky temperature; the 5R1C network has no outer surface temperature
and HiSim's weather no sky temperature (D11); 11.4.6 states the constant as the first approximation, and its NOTE 2
notes that even detailed methods may need time-averaged values to keep the surface coefficients at the standard
values. Consequence: the sky term of a building is one number (§4.4); ε enters only through h_r and is not a
configuration field.

*Amendment (decided by the author of the spec, 2026-12-09):* the value of h_r is a configuration field with 4.5 W/(m²K) as its default (D2's
amendment). It stays one value for the whole run, and the sky term one number.

**D11 — Δθ_er is the constant of 11.4.6, configurable per climate; the weather's longwave radiation is not read**
(decided by the author of the spec, 2026-11-27). 11.4.6 states the constant for the case that the sky temperature is not available from the climatic
data. It is available in one of HiSim's sources, the DWD test reference years, which carry the atmospheric longwave
irradiance on the horizontal plane (column A of the `.dat` files, W/m²), and in EPW files, whose reader exists on branch
`verification/step2-epw-weather` only; the weather producer carries neither (`weather/calculation.py`, `RAW_COLUMNS`),
and HiSim's files of the NSRDB, ERA5 and DWD 10- and 15-minute sources carry no such column (ERA5 itself publishes the
downward longwave radiation). In the Aachen reference year the difference θ_e − θ_sky derived from column A (θ_sky =
(A/σ)^¼) has a mean of 12.7 K and a median of 11.7 K, 4.3 K at the 10th and 22.6 K at the 90th percentile. Consequence:
the constant is within 15 % of the reference year's mean and every weather source works; the weather's sky temperature
stays a candidate for a later spec (Q1).

**D12 — A TABULA roof faces the sky with the share A_Estim_Roof / (A_Estim_Roof + A_Estim_UpperCeiling) of its area**
(decided by the author of the spec, 2026-12-02). TABULA's roof element is the construction that closes the heated zone at the top: the roof
itself where the attic is heated or absent, the upper ceiling under an unheated attic otherwise. The row says which
through its attic code `Code_AtticCond` and through its two area estimates, and the two agree on every row: of the
2853 rows with a roof area (`A_Roof_1` + `A_Roof_2`), 1994 estimate a roof only (share 1; codes -, C, NI, PI), 779 a
ceiling only (share 0; codes N, 0) and 80 both (code P). The estimates are taken because they also state the share of
the 80. `b_Transmission_Roof_*` is 1 in both cases in every German row, and `Code_RoofType` names the ceiling in 400 of
the 779 ceiling-only rows only. In the German rows the share is 1 for every FR row and for every TR row with a roof
area but three, and 0 for every UC and unknown row. Consequence: a ceiling under an unheated attic has no sky term and
no absorbed radiation (the attic's roof is D8's second sum); the 80 mixed rows are approximated by the share; a
configured `roof_area_in_m2` or `roof_u_value_in_watt_per_m2_per_kelvin` replaces the row's areas or U-value only, the
share, the type and the tilt stay the row's, so a configured roof on a UC row faces the sky with share 0 like the
row's own. The TABULA building derivation refuses, by row name, a roof with a share above 0 whose `Code_RoofType` is
neither TR nor FR (21 rows: France 12, Hungary 6, Serbia 3, all coded UC beside a roof estimate) and a roof area with
neither estimate (none today), instead of guessing a tilt or dividing 0 by 0. Noah Pflugradt confirmed on 2026-12-26 that
the 21 rows stay refused. RenoVisor reports such a row as the problem `tabula.unresolvable` at the house type; no country
a request may name has one.

**D13 — The building's α is a default: a surface that states its own solar absorptance keeps it, a surface that states
none takes `opaque_solar_absorptance`** (decided by the author of the spec, 2026-12-09). A default is a proposal that a more specific statement
replaces, and the rule is the same on both paths. It stands where the building's source states no value: the TABULA
table has no column for α, R_se or h_r, while a quantity a row states, the infiltration rate for one, takes none. The
TABULA building derivation states no α for a wall or roof surface, so the configured value reaches them all; a surface
of an explicit building states its own, as the ASHRAE 140 cases with α 0.1 and 0.9 will, or leaves it open. The
configuration field thus acts beside a `description` too, so the description spec's refusal of a field without effect in
the chosen path (its D6) does not concern it. Windows and the door keep α_k = 0 (D6). Consequence: `solar_absorptance`
of a surface may be `null`, which means the building's α. A description still writes the field, as that spec asks of
every field, so a reader sees that the building's value is taken. One expression in `envelope.py` resolves α_k for every
surface, with no distinction between the two paths.

## 3. Terms

Symbols as in clause 4 of ISO 13790; HiSim's names in §4.4.

- **Φ_sol** (W): the heat flow from the solar sources of the zone, Eq. 42, the sum of Φ_sol,k over the elements k;
  it enters the nodes through C.2 and C.3 and is negative at night under this spec.
- **Φ_sol,k** (W): the heat flow of element k, Eq. 44: F_sh,ob,k · A_sol,k · I_sol,k − v_k · F_r,k · Φ_r,k.
- **A_sol,k** (m²): the effective collecting area of element k, the area of a black body with the same solar gain
  (11.3.2 NOTE 1). Window: Eq. 45, F_sh,gl · g_gl · (1 − F_F) · A_w,p, what the window optics compute today. Opaque
  element: Eq. 46, α_S,c · R_se · U_c · A_c.
- **I_sol,k** (W/m²): the mean irradiance on the plane of element k over the timestep, from direct, diffuse and
  ground-reflected radiation by a recognised conversion (Annex F.2.2); HiSim: `pvlib.irradiance.get_total_irradiance`,
  isotropic sky, albedo 0.2 (`window.Window`).
- **F_sh,ob,k** (–): the shading reduction factor for external obstacles of element k, 11.4.4; TABULA's `F_sh_vert`
  and `F_sh_hor`.
- **α_S,c** (–): the solar absorption coefficient of an opaque surface.
- **R_se** (m²K/W): the external surface heat resistance of ISO 6946 (6.8 Table 7; Annex C: 1 / (h_ce + h_r)).
- **U_c** (W/(m²K)), **A_c** (m²): the thermal transmittance and the projected area of the element.
- **Φ_r** (W): the extra heat flow of an element by thermal radiation to the sky, Eq. 47: R_se · U_c · A_c · h_r · Δθ_er.
- **F_r** (–): the form factor between the element and the sky, 11.4.6.
- **v_k** (–): the sky view reduction factor of a wall or roof surface, the share of its sky it really sees (D4); 1 for a
  window or door.
- **Φ_sky** (W): the sky term of the building under this spec, Σ_k v_k · F_r,k · Φ_r,k, one number (§4.4).
- **h_r** (W/(m²K)): the external radiative heat transfer coefficient, Eq. 52 or its approximation 5 ε.
- **ε** (–): the emissivity of the external surface for thermal radiation.
- **Δθ_er** (K): the mean difference between the external air temperature and the apparent sky temperature.
- **b_tr** (–): the adjustment factor of an element whose other side is not the external environment (8.3.1); 1 for
  a surface to outdoor air.
- **β** (°): the tilt of a plane against the horizontal; **azimuth** (°): 180 south, 90 east, 270 west, 0 north, as
  the windows use it.
- **Surface**: one entry of the sky-facing list of D4: area, U-value, tilt, azimuth, shading factor, sky view reduction factor and solar
  absorptance α_k: its own value where it states one, else the building's α (D13); 0 for a window or door.

## 4. Design

### 4.1 The two terms, and why R_se · U appears in both

Both terms are a heat flow at the outer surface of an element times the share of it that reaches the inside. An
opaque surface absorbs α · I of the irradiance I on its plane. Under steady conditions with the same temperature
inside and out, the absorbed heat leaves the surface in two directions: outward through R_se to the air, inward
through the rest of the element, 1/U − R_se, to the room. The inward share is R_se / (R_se + 1/U − R_se) = R_se · U.
Eq. 46 is that share times the absorbed flux times the area, Φ = α · I · R_se · U · A, and A_sol = α · R_se · U · A
is the area of a black body that would let the same heat in. Thermal radiation to the sky is the same mechanism with
the sign reversed: the surface loses h_r · Δθ_er per m² to a sky that is Δθ_er colder than the air, reduced by its
view factor F_r, and the inward share R_se · U of that loss is drawn from the room: Eq. 47, Φ_r = R_se · U · A · h_r
· Δθ_er, with F_r in Eq. 44. Both terms vanish for a perfectly insulated element and grow in proportion to U: with the
values of D2 a vertical wall of U = 1 W/(m²K) draws 0.99 W/m² to the sky all year and gains 0.024 W per W/m² of
irradiance, 12 W/m² under 500 W/m².

The standard adds the sky term to the solar gains as a convenience (11.3.2 NOTE 2): it is a loss at the outer
surface, but the simple hourly method knows no outer surface, so the loss enters the inner nodes as a negative gain
through C.2 and C.3. The alternative of 11.3.5, an external operative temperature below the air temperature on
H_tr,em, is the same loss on the other side of the element; D1 does not take it.

### 4.2 Which surfaces count, with which geometry

For a TABULA row, after the floor-area scaling the transmission uses
(`TabulaBuildingDerivation.get_building_area_parameters`):

| Surface | Counts when | Area, U-value | Tilt β, azimuth | F_r | F_sh | α_k |
|---|---|---|---|---|---|---|
| Wall sub-area `A_Wall_i` | `b_Transmission_Wall_i` = 1 and area > 0 (D8) | scaled sub-area, `U_Actual_Wall_i` | 90°; a quarter each at 180, 90, 0, 270 (D3) | 0.5 | `F_sh_vert` | α |
| Roof sub-areas `A_Roof_1`, `A_Roof_2` | `b_Transmission_Roof_i` = 1 (D8) and share of D12 > 0 with `Code_RoofType` TR or FR; any other code beside a share > 0, and a roof area without an estimate, is refused by row name (D12) | scaled sub-areas times the share, `U_Actual_Roof_i` | TR: 35°, four quarters (D5); FR: 0°, no azimuth | 0.910 / 1 | `F_sh_hor` | α |
| The rest of wall and roof: sub-areas with b < 1 (D8), the ceiling's share of D12 | area > 0; listed so that the areas add up (D4) | scaled sub-area, its U-value | wall 90° in four quarters, roof 0° | 0 by the sky view | 0 | α |
| Window per direction | always | `scaled_window_areas_in_m2`, window U-value | 90° at the direction's azimuth; horizontal 0° | 0.5 / 1 | – (its solar part is Eq. 45 as today) | 0 |
| Door | always | door area, door U-value | 90°, no irradiance needed | 0.5 | – | 0 |
| Floor | never | | | | | |

Walls and roof follow one rule: each group carries Σ_i U_i · A_i of its exposed sub-areas, the roof times the share
of D12, in four equal quarters (one plane for a flat roof); a configured area or U-value stands in for the row's
(D8, D12). A_sol and Φ_r are linear in U · A, so no area-weighted U-value is needed: each exposed sub-area becomes
quarters of its own with its own U-value (decided by the author of the spec, 2026-12-14), and a row with two exposed wall sub-areas has eight wall
surfaces.

For an explicit building (D4) the list is used as written; each entry is one surface of the table with its own tilt,
azimuth, shading factor, sky view and α_k. The solar windows and the door of the description give the sky term of the last two
rows.

### 4.3 The per-surface terms

The F_r formula is fixed in the code; R_se, h_r, α and Δθ_er are configuration fields with the defaults of D2 (the
default of h_r is 5 ε with ε = 0.9; ε itself is no field). α_k of a surface is its own solar absorptance where it
states one and the configured α where it states none (D13): the TABULA building derivation states none for a wall or
roof surface and 0 for a window or the door; a surface of an explicit building states its own or leaves it open.

```
A_sol,k  = α_k · R_se · U_k · A_k                        [m²]   Eq. 46; α_k by D13, 0 for a window or door
Φ_abs,k  = F_sh,k · A_sol,k · I_k(t)                     [W]    Eq. 44, first term
Φ_r,k    = R_se · U_k · A_k · h_r · Δθ_er                [W]    Eq. 47, every surface, windows and door included
Φ_sky,k  = F_r(β_k) · v_k · Φ_r,k                        [W]    Eq. 44, second term; v_k the sky view of D4, 1 for a window or door
F_r(β)   = (1 + cos β) / 2                                [–]
```

### 4.4 Where each quantity is computed

The absorbed radiation is, like the window gain, F_sh · A_sol times the plane irradiance, so it belongs to the producer that
computes the plane irradiance: a pure function of the same weather and of the surfaces, cached under the same key
discipline (`roadmap/cache_service_spec.md` §3.1). The sky term depends on nothing that changes within a run, so it
is one number computed with the building. The timestep loop gains two additions and no calculation.

*Amendment (Noah Pflugradt, 2026-12-26):* the terms take effect at once for every house. They do not wait for the
simulation of roller shutters, although a Spanish house shows too much cooling demand without them. Both calculations
that size a cooling device count the terms as well, so that the device fits the house that is simulated.

| Quantity | Module, function | When | Cached |
|---|---|---|---|
| The sky-facing surfaces of a TABULA row (D3, D5, D7, D8, D12) | `building/tabula_derivation.py`, the TABULA building derivation (`TabulaBuildingDerivation.get_sky_facing_surfaces`, reached through `TabulaBuildingDerivation.description`); the surface dataclass `SkyFacingSurfaceDescription` in `building/description.py`, beside `WindowDescription` and checked like it (decided by the author of the spec, 2026-12-14: `envelope.py` imports the description's checks, so the class there would close an import cycle with the field of D4) | with the building | – |
| A_sol,k, Φ_r,k and Φ_sky,k of one surface, F_r(β) | `building/envelope.py`, pure functions of the surface and the configured values | with the building | – |
| Φ_sky = Σ_k Φ_sky,k = Σ_k v_k · F_r,k · Φ_r,k, one number | `building/envelope.py`, pure function of the description's surfaces, solar windows, window and door; called by `BuildingModelParameters.set_constants`, for a TABULA and an explicit building alike | with the building | – |
| I_k(t) per distinct plane (tilt, azimuth) | `building/solar_gains.py` with `window.Window.irradiance_on_plane_in_watt_per_m2`, which replaces the window's own `calc_solar_heat_gains`: computed once per plane, for the whole run at a time, and multiplied by every F_sh · A_sol on that plane, windows and surfaces alike | in the preparation phase, before the devices are sized | yes |
| Φ_opaque(t) = Σ_k F_sh,k · A_sol,k · I_k(t) | `building/solar_gains.py`, `produce_solar_gains`: second column `solar_gain_through_opaque_elements` beside `solar_gain_through_windows`; each surface's plane and shaded collecting area F_sh,k · A_sol,k, computed with the building by `envelope.py` (`BuildingModelParameters.opaque_surface_geometries`), are key material of `SolarGainsInputs`, so a changed surface, α_k, R_se or arithmetic moves the key through that number (decided by the author of the spec, 2026-12-15); a surface with F_sh,k · A_sol,k = 0 (α_k = 0, or F_sh,k = 0 for one that gets no sun) is skipped | in the preparation phase (`SolarGainsStep` of `building/preparation.py`), before the devices are sized | yes, in the same entry as the window gains |
| Φ_sol(t) = Φ_windows(t) + Φ_opaque(t) − Φ_sky | `building/rc_network.py`, `BuildingRcNetwork.net_solar_heat_gains_in_watt`, called by `Building.i_simulate` and by the design cooling load | every timestep | – |
| The design cooling load that sizes an air conditioner | `building/design_cooling_load.py`, for RenoVisor through `renovisor/cooling_load.py`: the same Φ_sol over an hourly year | when the device is sized | – |
| The node split C.2 and C.3, the Crank–Nicolson step, the theoretical demand C.4, the losses of the energy balance | the unchanged functions of `building/rc_network.py`, called with Φ_sol instead of the window gain | every timestep | – |

A dark timestep (no irradiance) is 0 in both columns; Φ_sky needs no timestep. With four wall planes that coincide with
the window planes and up to four roof planes the producer evaluates at most nine planes instead of up to thirteen
surfaces. It calls pvlib once per plane with the whole run's series, 0.1 s for a year of minutes, because every change of a
U-value needs new series. The layering rule of `solar_gains.py` (no component, no simulator, no repository)
holds and its import closure stays as it is: `envelope.py` cannot join it, because it imports the building description
and with it the building package (decided by the author of the spec, 2026-12-15).

### 4.5 How Φ_sol enters the network and the energy balance

C.1 to C.3 split Φ_int and Φ_sol onto the nodes: Φ_ia = 0.5 · Φ_int to the air, Φ_m = (A_m / A_t) · (0.5 · Φ_int +
Φ_sol) to the mass, Φ_st = (1 − A_m / A_t − H_tr,w / (9.1 · A_t)) · (0.5 · Φ_int + Φ_sol) to the surface, and the
remainder H_tr,w / (9.1 · A_t) reaches no node (`GainsLostThroughWindowsInWatt`). With the new Φ_sol nothing changes
in these expressions (`BuildingRcNetwork.calc_internal_heat_flows_from_internal_gains_and_solar_gains`); at night the two
inner nodes receive a negative input. The heated zone's balance (`Building.heat_losses_to_outside_in_watt`,
`tests/test_building_energy_ports.py`) reads

```
Φ_int + Φ_windows + Φ_opaque + Φ_HC = ventilation + transmission(w) + transmission(em)
                                     + gains lost through windows + sky radiation loss + stored
```

so the sky term is a `LOSS` port of its own and the absorbed radiation a second `CONSUMPTION` port on the solar
carrier. The theoretical heating and cooling demand
(C.4, `calc_theoretical_thermal_building_demand_for_building`) takes the same Φ_sol.

*Amendment (2026-12-28):* with s = H_tr,w / (9.1 · A_t), the "gains lost through windows" are
s · (0.5 · Φ_int + Φ_windows + Φ_opaque) and the sky radiation loss is (1 − s) · Φ_sky. Before, they were
s · (0.5 · Φ_int + Φ_sol) and Φ_sky, with the same sum; the first was negative on most nights (−0.4 W in the default house
with 275 W of internal gains), because it contained −s · Φ_sky. A `LOSS` port states heat that leaves the heated zone.
The split gives s · Φ_sky to no node, so the zone never supplies it and loses only the rest: 190.8 W of the 192.3 W the
default house radiates. The building's report states both numbers.

### 4.6 Configuration, outputs, switch-off

- Four fields of `BuildingConfig`, each a default that a stated value replaces (D2, D13):
  `opaque_solar_absorptance: float = 0.6` (α), `sky_temperature_difference_in_kelvin: float = 11.0` (Δθ_er, D11),
  `external_surface_resistance_in_m2_kelvin_per_watt: float = 0.04` (R_se) and
  `external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = 4.5` (h_r). Each is refused unless
  finite and ≥ 0, the absorptance also unless ≤ 1, and R_se unless R_se · U_k ≤ 1 for every surface, the windows and the
  door included, the inward share of §4.1 being no more than the whole. All four act on a TABULA building and on an explicit one; the absorptance is
  the default of every surface that states none (D13).
- `BuildingDescription.sky_facing_surfaces` (D4): a tuple of surfaces, mandatory, all parts of the wall and the roof; each with
  `area_in_m2`, `u_value_in_watt_per_m2_per_kelvin`, `tilt_angle_in_degrees` (0 to 90), `azimuth_angle_in_degrees`
  (`null` exactly at tilt 0), `external_shading_reduction_factor` (0 to 1), `sky_view_reduction_factor` (0 to 1) and `solar_absorptance` (0 to 1, or `null`
  for the building's α, D13), validated like the windows of that spec.
- Outputs of `Building`: `SolarGainThroughOpaqueElementsInWatt` (energy port `CONSUMPTION`, `SOLAR`, environment
  `SOLAR`, like the window gain) and `SkyRadiationLossInWatt` (energy port `LOSS`, `ROOM_HEAT`; the part (1 − s) · Φ_sky
  that is a loss of room heat, see the amendment of §4.5; never negative, constant over the run). `SolarGainThroughWindows` keeps its name, its meaning and its KPI. The two new
  outputs get a KPI each beside it, the absorbed radiation and the sky loss of the year in kWh, which the comparison
  of §6 reads, and `TotalThermalPowerToResidence` adds the net Φ_sol with the whole Φ_sky, what enters the gain split (decided by the author of the spec, 2026-12-15).
- α = 0 makes the second column zero and Δθ_er = 0 the sky term zero; Φ_sol = Φ_windows + 0.0 − 0.0 is bit-identical
  to today's gain, so a run with both reproduces today's results exactly.

### 4.7 Worked numbers for the default house

`DE.N.SFH.05.Gen.ReEx.001.002`, scaling factor 1, Aachen 1995–2012 (`aachen_center.dat`). The annual plane
irradiances are pvlib's isotropic sums of that file: horizontal 1067 kWh/m²; vertical S 840, E 650, N 418, W 688;
35° S 1188, E 976, N 748, W 1001. 1.98 W per W/K is R_se · h_r · Δθ_er = 0.04 · 4.5 · 11; 0.024 is α · R_se.

| Surface | U · A (W/K) | Rule | Φ_sky,k = F_r · Φ_r (W) | F_sh · A_sol (m²) | Absorbed per year (kWh) |
|---|---|---|---|---|---|
| Wall 1: 141.2 m², U 0.234, b 1 | 33.0 | four quarters at 90° | 0.5 · 1.98 · 33.0 = 32.7 | 0.119 per quarter (α 0.6, F_sh 0.6) | 0.119 · 2597 = 309 |
| Wall 2: 8.7 m², U 0.213, b 0 | – | excluded (D8) | 0 | 0 | 0 |
| Roof: 168.9 m², U 0.41, TR, share 1 | 69.2 | 35°, four quarters (D5) | 0.910 · 1.98 · 69.2 = 124.7 | 0.332 per quarter (F_sh 0.8) | 0.332 · 3913 = 1301 |
| the same roof horizontal (Q3) | 69.2 | 0° | 1 · 1.98 · 69.2 = 137.1 | 1.330 | 1.330 · 1067 = 1418 |
| Windows: 25.0 m² over all directions (S 6.3, E 5.7, N 4.1, W 8.9), U 1.3 | 32.5 | vertical | 0.5 · 1.98 · 32.5 = 32.2 | – | – |
| Door: 2.1 m², U 1.3 | 2.7 | vertical | 2.7 | – | – |
| Floor: 115.8 m² | – | never | 0 | 0 | 0 |
| **Sum, roof at 35°** | | | **192.3 W = 1685 kWh/a** | | **1610** |
| Sum, roof horizontal | | | 204.7 W = 1793 kWh/a | | 1727 |

Peaks: a wall quarter under 836 W/m² gains 99 W, a 35° roof quarter under 1040 W/m² 346 W, the horizontal roof under
916 W/m² 1218 W.

## 5. What changes and what does not

- **Results:** every building moves, because every TABULA row has exposed walls. The sky term raises the heating
  demand in every hour of the heating season; the absorbed radiation lowers it in sunny hours and raises the indoor
  temperature and the cooling demand in summer. The default house gets about 192 W of sky loss and 1.6 MWh/a of
  absorbed radiation (§4.7); §7 holds the first yearly results. 60 s results are not bit-identical; with α = 0 and Δθ_er = 0 they are.
- **Public interfaces:** two outputs with a KPI each and four configuration fields on `BuildingConfig`, one field on
  `BuildingDescription` (D4), one more column of the TABULA row read (`F_sh_hor`, D7), a second column in the
  solar-gains cache entry, a new module `building/envelope.py`. No output, KPI or field is renamed; inside the package the irradiance on a plane replaces the window's own gain. RenoVisor gets the heads-up for
  a result change (`system_docs/results_and_interfaces.md` §2, step 5); the building's report (`Building.__str__`)
  states the surfaces and the sky term.
- **Goldens and twins:** all KPI goldens are re-blessed through `golden-update.yml` with the deltas listed in the
  pull request; the realized twins are re-recorded because the configuration gains fields; the characterization
  golden gains the sky term and, for the 21 rows D12 refuses, a refusal in place of numbers, the one behaviour change
  of the first pull request (§9); it leaves out the surfaces with the description that holds them, and the tests on
  named rows check them; every solar-gains cache entry is recomputed once, since the key
  moves with the producer's code.
- **Verification suite** (branch `verification_spec`): §3.2.9 of its spec records both terms as a model deviation;
  once this is built, the entry goes, the cases state their walls and roof as surfaces of the description with their
  orientation, an air-to-air U-value and the α of the case (0.1, 0.6 or 0.9 in the ASHRAE 140 series), and the
  suite's irradiance per orientation feeds the surfaces as it feeds the windows.
- **Unchanged:** the window optics and their gain, the conductances including the thermal bridges (D9), the thermal
  mass, the weather producer (D11), the node split and the solver. The design heat load
  (`BuildingModelParameters.get_max_thermal_building_demand`) stays transmission plus ventilation as in EN 12831,
  without Φ_sky (decided by the author of the spec, 2026-12-15), so every heat generator and heating curve sized from it is unchanged. An air conditioner sized from the design cooling
  load gets larger (§7). The sized
  generators meet the sky loss from their margin, and the heat-pump household's heating-season underheating at 900 s
  rises from 1.25 h to 1.75 h.

## 6. Verification

- Unit tests of the pure functions of `envelope.py`: F_r(0°) = 1, F_r(90°) = 0.5, F_r(45°) = 0.854; a wall of
  10 m² with U = 1 W/(m²K) and F_sh = 1 under 500 W/m² absorbs 0.6 · 0.04 · 1 · 10 · 500 = 120 W; its Φ_r is
  0.04 · 1 · 10 · 4.5 · 11 = 19.8 W, of which it radiates F_r · Φ_r: 9.9 W vertical, 19.8 W horizontal, 16.9 W at 45°.
  A surface that states no α takes the configured one; a surface that states 0.9 keeps it beside a configured 0.6
  (D13). With R_se configured as 0.05 m²K/W the same wall absorbs 150 W and its Φ_r is 24.75 W; with h_r configured
  as 4.0 W/(m²K) beside the default R_se its Φ_r is 17.6 W (D2).
- The TABULA building derivation on named rows: the default house (TR, share 1; four wall quarters, four roof
  quarters, wall 2 against the unheated space as four quarters without sun and sky, the five window entries of the row, one door);
  a UC row (share 0, the roof only as a surface without sun and sky); one of the 80
  mixed rows (share between 0 and 1); a row with a configured facade area (the row's split), one with a configured roof U-value
  and a UC row with a configured roof area (share 0); one of the 21 UC rows with a roof estimate,
  refused by name; an Irish flat-roof row whose second roof sub-area has b = 0 (without sun and sky, D8). The window entries of the
  default house carry the areas per direction, 25.0 m² together (D6).
- The quarter rule: the four wall quarters sum to Σ U_i · A_i of the exposed sub-areas, the roof quarters to the
  roof's share.
- The producer: the second column is zero in a dark timestep; a surface on a window's plane uses the window's
  irradiance (one evaluation per plane, asserted by a counting fake); the cache key moves when a surface's plane or
  F_sh · A_sol changes, α and R_se reach F_sh · A_sol and the building's name does not; the layering closure of
  `tests/test_building_solar_gains_producer.py` stays without `envelope.py`.
- With α = 0 and Δθ_er = 0 the one-day snapshot (`tests/test_building_one_day_snapshot.py`) reproduces the results from before
  this spec bit for bit.
- The heated zone's energy balance closes with the two new ports in every step (`tests/test_building_energy_ports.py`,
  `tests/test_energy_balance_building.py`), the sky term as a loss and the absorbed radiation as a gain.
- The golden gate, with the KPI deltas per twin in the pull request.
- Every TABULA building before and after, on the cluster (decided by the author of the spec, 2026-12-09): each building code the characterization
  sweep builds (`tests/test_building_characterization.py`, about 2850 codes), less the 21 that D12 refuses, runs a full
  year on the commit the second pull request starts from and on its head, through the HPC harness
  (standalone repo `hisim-hpc-harness`, runner `hisim`). The comparison lists per code the change of the building's KPIs (theoretical
  heating and cooling demand of C.4, minimum and maximum indoor air temperature, degree hours below the heating and
  above the cooling set point) and of the heat the heating system delivers, beside the sky loss and the absorbed
  radiation of the year, which the run after reports for that building. Whether a change is plausible is for
  the author of the spec to judge; no limit is set here. A code whose run fails in either batch is listed with its error, not dropped.
  Proposed set-up: the twin `household_gas_building_sizer` with the code as `building_code` and the row's own number
  of apartments; the Aachen reference year for every code, so that only the building differs; 60 s.
- The weather's sky temperature against the constant (decided by the author of the spec, 2026-12-09), run after the second pull request as a
  measurement, not as a feature; D11 stands. The default house under the Aachen reference year runs a full year with
  Δθ_er = 11 K and with the hourly Δθ_er(t) = θ_e(t) − θ_sky(t) of the same file, θ_sky = (A/σ)^¼ from its column A
  (D11), brought to the timestep as the weather producer brings the air temperature. Φ_sky is linear in Δθ_er, so the
  second run takes Φ_sky · Δθ_er(t) / 11 K in place of the one number; h_r stays 4.5 W/(m²K) (D10), so the two runs
  differ by D11 alone. The series enters through the measurement script, outside the package; the weather producer and
  the configuration read no longwave column. Compared: the KPIs of the comparison above, the largest theoretical
  heating demand of a timestep and the sky loss of the year. Proposed: the twin and step length of the comparison
  above, and a third run with the constant at the mean of the series (12.7 K), which separates the level of Δθ_er
  from its course in time.

## 7. Measured results

Whole years at 900 s, the commit before the second pull request against its head (2026-12-26). The first three houses are
the gas-boiler household with another building and weather and without cooling; there the cooling demand is the theoretical one
that would hold 25 °C. The fourth is the air-conditioned household with its fixed unit at 24 °C; a run at 60 s gives the same
changes to within a percent.

| House | Weather | Heat delivered (kWh) | Cooling demand (kWh) | Degree hours above 26 °C | Absorbed / to the sky (kWh) |
|---|---|---|---|---|---|
| Default German house, DE.N.SFH.05…001.002 | Aachen | 10 915 → 11 279 (+3.3 %) | 1 990 → 2 558 (+29 %) | 1 137 → 1 529 | 1 610 / 1 685 |
| Irish detached house as built, IE.N.SFH.06…001.001 | Dublin | 23 174 → 23 806 (+2.7 %) | 10 → 16 | 1 → 2 | 1 608 / 2 374 |
| Dutch terraced house as built, NL.N.TH.04…001.001 | Amsterdam | 9 150 → 9 500 (+3.8 %) | 2 357 → 2 515 (+6.7 %) | 1 299 → 1 395 | 689 / 1 033 |
| Air-conditioned house, ES.ME.SFH.04…001.003 | Seville | 5 917 → 5 789 (−2.2 %) | delivered 5 671 → 6 262 (+10 %), theoretical 5 392 → 6 496 (+20 %) | 3 → 29 | 2 921 / 1 892 |

The design cooling load at 25 °C, which sizes an air conditioner: 0 W before and after for a detached house as built in Dublin,
3 430 → 3 887 W for a terraced house as built in Amsterdam, 3 240 → 4 087 W for a detached one in Aachen, 2 781 → 4 566 W in
Barcelona and 1 723 → 2 085 W there after a refurbishment. Badly insulated roofs gain most.

Still to be reported here: the ASHRAE 140 base cases and the in-depth cases with α 0.1 and 0.9 of the verification suite
before and after, against their reference ranges; the comparison of every TABULA building before and after as the
distribution of each change over the catalogue, with the table per code attached to the pull request; and the runs with the
weather's sky temperature against the constant (§6).

## 8. Open questions

Q1 to Q4 are decided; nothing is open.

- **Q1. Δθ_er: the constant, or the weather's sky temperature.** *Decided (by the author of the spec, 2026-11-27):* the constant, D11.
- **Q2. The value set.** *Decided (by the author of the spec, 2026-11-27):* ISO 13790 with the R_se and ε of ISO 6946, D2: R_se 0.04 m²K/W,
  h_r 4.5 W/(m²K). The set of ISO 52016-1 Table 25, R_se 0.0414 m²K/W and h_r 4.14 W/(m²K), is ruled out by
  h_r = 4.5.
- **Q3. The tilt of a TABULA pitched roof.** *Decided (by the author of the spec, 2026-11-27):* 45° in four quarters, D5; since its amendment 35°.
- **Q4. The build order against the building description spec.** *Decided (by the author of the spec, 2026-11-27):* the work starts
  now, in parallel; D4 and §9.

## 9. Beads

Two pull requests, one bead each. The first builds on the description spec's first pull request, whose TABULA building
derivation and `BuildingDescription` it extends (D4), and adds no configuration field and changes no simulation result:
it computes with the constants of D2, the KPI goldens and the twins stay, and the characterization golden gains the sky
term. Its one behaviour change is D12's refusal: the 21 rows the golden pins with numbers today get a refusal entry in
their place, listed in the pull request; everything else in it is verifiable as unchanged, as D9 of the description spec
does it. The second adds the four configuration fields and carries the one result change, the whole golden gate and the
comparison of every TABULA building before and after (§6). The explicit building specification of the description spec
states the description in full, so its examples and recorded files gain the field in the first pull request. A third
bead holds the measurement with the weather's sky temperature (§6), which follows the second pull request and adds no
code to the package.

| Bead | Content | PR |
|---|---|---|
| hisim-opaque-solar-sky-pleq.1 (P2) | the first pull request: `envelope.py` with its tests; `sky_facing_surfaces` on `BuildingDescription` (D4), derived by the TABULA building derivation, with tests on named rows and the refusals (§6); the sky term in the model parameters; the report lines; the golden's regeneration (the sky term, the 21 refusals); the explicit building specification's examples and records with the field | – |
| hisim-opaque-solar-sky-pleq.2 (P2) | the second pull request: the four configuration fields; the producer column and the shared planes; the composition in `i_simulate`; the outputs and ports with their KPIs; the energy-balance and switch-off tests; the goldens and twins; the RenoVisor heads-up; the comparison of every TABULA building before and after on the cluster (§6) | – |
| hisim-opaque-solar-sky-pleq.4 (P2) | the measurement with the weather's sky temperature against the constant (§6): the measurement script with its tests, the runs and their numbers in §7; after the second pull request | – |
