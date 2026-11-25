"""NRevolution::EChaosType names -> what vanilla's CChaosReward / ChaosInfo hold for them (G4, docs/revolution.md, handbook 13).

Measured on the 1,895 vanilla rewards that have a ChaosInfo (build/g4/chaos_wiring.json, tools/re/g4_chaos_wiring.py): the reward's
`icon` and the ChaosInfo `Type` are the enum value, `type` (the display text, also ChaosInfo `Name`) and `string_id` (ChaosInfo
`String_id` = hashlittle(string_id), 0xDEADBEEF without one) are the same for every reward of a type, `chaos` = ChaosInfo `Amount` =
the points. The types left out are mission / debug ones (13 POLICE_STATION, 31 HIDDEN_OBJECT, 36 PERSIST_NO_CHAOS, ...).
"""

# name: (enum value, display text, string_id, vanilla amount)
CHAOS = {
    "ANTENNA_TOWER": (0, "ANTENNA TOWER", "chaos_object_antenna_tower", 500),
    "BILLBOARD": (1, "BILLBOARD", "chaos_object_billboard", 500),
    "CAPTAIN": (2, "Captain", "chaos_object_captain", 250),
    "CIRCUIT_BREAKER": (3, "CIRCUIT BREAKER", "chaos_object_circuit_breaker", 1000),
    "CORE_ELECTRICAL_UNIT": (4, "CORE ELECTRICAL UNIT", "chaos_object_core_electrical_unit", 2500),
    "DOPPLER_RADAR": (5, "DOPPLER RADAR", "chaos_object_doppler_radar", 1000),
    "FRAGMENTATION_TOWER": (6, "FRAGMENTATION TOWER", "chaos_object_fragmentation_tower", 2500),
    "FUEL_TANK": (7, "FUEL TANK", "chaos_object_fuel_tank", 1000),
    "GENERATOR": (8, "GENERATOR", "chaos_object_generator", 1500),
    "JAIL_CELL": (9, "Jail Cell", "chaos_object_jail_cell", 500),
    "LONG_RANGE_RADAR": (10, "LONG-RANGE RADAR", "chaos_object_long_range_radar", 2000),
    "MONITORING_SYSTEM": (11, "MONITORING SYSTEM", "chaos_object_monitoring_system", 2000),
    "POLICE_GATE": (12, "Call in the rebels", "chaos_object_police_gate", 500),
    "PROJECTOR": (14, "PROJECTOR", "chaos_object_projector", 1000),
    "PROPAGANDA_VAN": (15, "PROPAGANDA VAN", "chaos_object_propaganda_van", 500),
    "RADAR_SPIRE": (17, "RADAR SPIRE", "chaos_object_radar_spire", 3000),
    "RADIO_TELESCOPE": (18, "RADIO TELESCOPE", "chaos_object_radio_telescope", 5000),
    "SATELLITE_DISH": (19, "SATELLITE DISH", "chaos_object_satellite_dish", 500),
    "SPEAKER": (21, "SPEAKER", "chaos_object_speaker", 500),
    "SPHERE_TANK": (22, "SPHERE TANK", "chaos_object_sphere_tank", 2500),
    "STATUE": (23, "STATUE", "chaos_object_statue", 1000),
    "SUBSTATION_CONTROLS": (24, "SUBSTATION CONTROLS", "chaos_object_substation_controls", 500),
    "TRANSFORMER": (25, "TRANSFORMER", "chaos_object_transformer", 1000),
    "TURBINE": (26, "TURBINE A", "chaos_object_turbine", 1500),
    "WATER_TOWER": (27, "WATER TOWER", "chaos_object_water_tower", 2000),
    "CELL_GENERATOR": (28, "Cell Generator A", "chaos_object_generator", 1500),
    "POLICE_HAVOC": (30, "HAVOC", "chaos_object_havoc", 3000),
    "TURBINE_B": (32, "TURBINE B", "chaos_object_turbine", 1500),
    "CELL_GENERATOR_B": (33, "Cell Generator B", "chaos_object_generator", 1500),
    "CELL_GENERATOR_C": (34, "Cell Generator C", "chaos_object_generator", 1500),
    "FOW_TRANSPONDER": (35, "RETRACTABLE TRANSPONDER", "chaos_object_transponder", 3000),
    "COMMANDER": (37, "Commander", "chaos_object_commander", 250),
    "HERO_EXC": (39, "hero excavator", "chaos_object_hero_excavator", 100),
    "BAV_REF_STATION": (40, "bavarium refinery station", "chaos_object_bav_refinery", 100),
    "BAV_DUMP_TRAILER": (41, "bavarium dump trailer", "chaos_object_bav_dump", 100),
    "CELL_GENERATOR_D": (44, "Cell Generator D", "chaos_object_generator", 1500),
}
# the types UpdateSettlementProgress does not count for the achievement statistic only (liberation counts them all)
NO_ACHIEVEMENT = (2, 9, 11, 12, 13, 30, 31, 36, 37)

# NRevolution::ESettlementType 0-26 (PDB; the PDA icon is picked by the type)
SETTLEMENT = ["VILLAGE", "TOWN", "CITY", "CAPITAL", "LIGHTHOUSE", "HARBOR", "AIRPORT", "TRAIN_STATION", "FARM", "PRISON",
              "PRESS_CENTER", "OVERLOOK", "SAFEHOUSE", "MILITARY_OUTPOST", "MILITARY_BASE", "MILITARY_AIRBASE", "MILITARY_RADAR",
              "BOSS", "MISSION", "PROVINCE_BATTLE_MISSION", "MONASTERY", "SKYFORTRESS", "DETENTION_CAMP", "WEAPONS_DEPOT",
              "EDEN_SCIENCE_STATION", "TOPSEC", "PRISONER_PROCESSING"]


def chaos_entry(name):
    """(enum value, display, string_id, amount) of a type given by name; ValueError with the choices otherwise."""
    if name not in CHAOS:
        raise ValueError("chaos type %r: one of %s" % (name, ", ".join(CHAOS)))
    return CHAOS[name]
