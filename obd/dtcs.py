"""Plain-language meanings for common diagnostic trouble codes."""

PREFIX = "PCBU"


def dtc_code(high: int, low: int) -> str:
    prefix = PREFIX[(high >> 6) & 0x3]
    digit = (high >> 4) & 0x3
    return f"{prefix}{digit}{high & 0x0F:X}{low:02X}"


def category(code: str) -> str:
    if len(code) < 4 or code[0] != "P":
        return "Network or body module"
    if code[1] in "13":
        kind = "Manufacturer-specific powertrain"
    else:
        kind = "Generic powertrain"
    area = {
        "0": "fuel and air metering",
        "1": "fuel and air metering",
        "2": "injector circuit",
        "3": "ignition or misfire",
        "4": "emission controls",
        "5": "idle, speed, and inputs",
        "6": "computer or output circuit",
        "7": "transmission",
        "8": "transmission",
        "9": "transmission or module",
    }.get(code[2], "powertrain")
    return f"{kind}, {area}"


def _table() -> dict[str, str]:
    text = {
        "P0100": "Mass airflow sensor circuit fault.",
        "P0101": "Mass airflow sensor signal is out of its expected range.",
        "P0102": "Mass airflow sensor signal is too low.",
        "P0103": "Mass airflow sensor signal is too high.",
        "P0106": "Manifold pressure sensor signal is out of range.",
        "P0107": "Manifold pressure sensor signal is too low.",
        "P0108": "Manifold pressure sensor signal is too high.",
        "P0112": "Intake air temperature sensor reads too low.",
        "P0113": "Intake air temperature sensor reads too high.",
        "P0116": "Engine coolant temperature does not change the way the computer expects.",
        "P0117": "Engine coolant temperature sensor reads too low.",
        "P0118": "Engine coolant temperature sensor reads too high.",
        "P0121": "Throttle position sensor signal is out of range.",
        "P0122": "Throttle position sensor signal is too low.",
        "P0123": "Throttle position sensor signal is too high.",
        "P0125": "Engine is not warming into closed-loop fuel control.",
        "P0128": "Coolant is staying cooler than the thermostat should allow. A thermostat that is stuck open is a common cause.",
        "P0131": "Upstream oxygen sensor voltage stuck low, bank 1.",
        "P0132": "Upstream oxygen sensor voltage stuck high, bank 1.",
        "P0133": "Upstream oxygen sensor is responding too slowly, bank 1.",
        "P0134": "Upstream oxygen sensor shows no activity, bank 1.",
        "P0135": "Upstream oxygen sensor heater circuit fault, bank 1.",
        "P0137": "Downstream oxygen sensor voltage stuck low, bank 1.",
        "P0138": "Downstream oxygen sensor voltage stuck high, bank 1.",
        "P0141": "Downstream oxygen sensor heater circuit fault, bank 1.",
        "P0155": "Upstream oxygen sensor heater circuit fault, bank 2.",
        "P0161": "Downstream oxygen sensor heater circuit fault, bank 2.",
        "P0171": "Fuel system too lean, bank 1. A vacuum leak, a weak fuel pump, or a dirty airflow sensor are typical causes.",
        "P0172": "Fuel system too rich, bank 1. Extra fuel or a leaking injector are typical causes.",
        "P0174": "Fuel system too lean, bank 2.",
        "P0175": "Fuel system too rich, bank 2.",
        "P0200": "Fuel injector circuit fault.",
        "P0300": "Misfire on more than one cylinder. Plugs, coils, a vacuum leak, or low fuel pressure are the usual places to start.",
        "P0316": "Misfire detected during the first seconds after startup.",
        "P0325": "Knock sensor circuit fault.",
        "P0335": "Crankshaft position sensor circuit fault.",
        "P0340": "Camshaft position sensor circuit fault.",
        "P0341": "Camshaft position sensor signal is out of range.",
        "P0401": "Exhaust gas recirculation flow is lower than expected.",
        "P0420": "Catalyst efficiency below threshold, bank 1. Rule out misfires and fuel-trim problems before replacing the converter.",
        "P0430": "Catalyst efficiency below threshold, bank 2.",
        "P0440": "Evaporative emissions system fault. Check the gas cap and its seal, then the vapor hoses.",
        "P0441": "Evaporative purge flow is incorrect.",
        "P0442": "Small evaporative emissions leak. Check the gas cap o-ring and the vapor hoses.",
        "P0443": "Evaporative purge valve circuit fault.",
        "P0446": "Evaporative vent control fault.",
        "P0455": "Large evaporative emissions leak. A loose cap, a cracked o-ring, or a disconnected vapor hose are the usual causes.",
        "P0456": "Very small evaporative emissions leak. A cracked gas-cap o-ring is a common cause on these Chrysler vehicles. Check the cap seal, then the vapor hoses and the vent solenoid.",
        "P0457": "Evaporative leak consistent with the fuel cap being off or loose. Tighten the cap until it clicks.",
        "P0452": "Evaporative pressure sensor voltage is low.",
        "P0453": "Evaporative pressure sensor voltage is high.",
        "P0506": "Idle speed lower than expected.",
        "P0507": "Idle speed higher than expected. A vacuum leak or a dirty throttle body are common causes.",
        "P0562": "System voltage is low while running.",
        "P0563": "System voltage is high while running.",
        "P0601": "Powertrain controller memory fault.",
        "P0700": "The transmission controller asked for the check-engine light. A more specific transmission code is usually stored with it.",
        "P0730": "Incorrect gear ratio.",
        "P0740": "Torque converter clutch circuit fault.",
        "P2096": "Post-catalyst fuel trim too lean, bank 1.",
        "P2097": "Post-catalyst fuel trim too rich, bank 1.",
        "P2187": "Fuel system too lean at idle, bank 1.",
        "P2188": "Fuel system too rich at idle, bank 1.",
        "U0100": "Lost communication with the engine controller.",
        "U0101": "Lost communication with the transmission controller.",
        "U0121": "Lost communication with the ABS controller.",
        "U0140": "Lost communication with the body controller.",
    }
    for cylinder in range(1, 9):
        text[f"P020{cylinder}"] = f"Fuel injector {cylinder} circuit fault."
        text[f"P030{cylinder}"] = f"Misfire detected on cylinder {cylinder}."
    return text


DTC_TEXT = _table()


def explain(code: str) -> str:
    known = DTC_TEXT.get(code)
    if known:
        return known
    if code.startswith(("P1", "P3")):
        return "Manufacturer-specific code. Match it to this vehicle's service information for the official definition."
    return "Diagnostic trouble code. Match the exact code to this vehicle's engine when you look up the repair."


def _entry(explanation: str, causes: list[str], checks: list[str]) -> dict:
    return {"explanation": explanation, "causes": list(causes), "checks": list(checks)}


def _sensor_block(start: int, name: str, low: str, high: str, causes: list[str], checks: list[str]) -> dict[str, dict]:
    """Five-code circuit family: fault, range, low, high, intermittent."""
    texts = {
        0: f"{name} circuit fault.",
        1: f"{name} signal is outside the range the computer expects.",
        2: f"{name} signal is stuck low. {low}".strip(),
        3: f"{name} signal is stuck high. {high}".strip(),
        4: f"{name} signal drops out or jumps.",
    }
    found = {}
    for offset, explanation in texts.items():
        code = f"P{start + offset:04d}"
        found[code] = _entry(explanation, causes, checks)
    return found


def _o2_block() -> dict[str, dict]:
    blocks = (
        (0x130, "bank 1 sensor 1", "upstream"),
        (0x136, "bank 1 sensor 2", "downstream"),
        (0x13C, "bank 1 sensor 3", "downstream"),
        (0x142, "bank 1 sensor 4", "downstream"),
        (0x150, "bank 2 sensor 1", "upstream"),
        (0x156, "bank 2 sensor 2", "downstream"),
        (0x162, "bank 2 sensor 3", "downstream"),
    )
    kinds = (
        "circuit fault",
        "voltage stuck low",
        "voltage stuck high",
        "response is too slow",
        "shows no activity",
        "heater circuit fault",
    )
    found = {}
    for start, where, role in blocks:
        for offset, kind in enumerate(kinds):
            code = f"P{start + offset:04X}"
            if role == "upstream":
                causes = [
                    "Aging sensor or contaminated element",
                    "Exhaust leak ahead of the sensor",
                    "Wiring or connector fault at the sensor",
                    "A fuel-trim or misfire problem making the reading look bad",
                ]
                checks = [
                    "Confirm the engine is in closed loop and the sensor switches around 0.45 V",
                    "Look for exhaust leaks and damaged wiring before replacing the sensor",
                    "Fix fuel trim and misfires first when the reading is lazy rather than dead",
                ]
            else:
                causes = [
                    "Aging downstream sensor",
                    "Exhaust leak or a catalyst that is no longer storing oxygen",
                    "Heater or wiring fault",
                ]
                checks = [
                    "Compare this sensor with the upstream sensor on the same bank",
                    "A steady downstream voltage with a switching upstream sensor points at the catalyst or this sensor",
                    "Check the heater fuse and the connector before replacing parts",
                ]
            if "heater" in kind:
                causes = ["Open or shorted heater circuit", "Blown heater fuse", "Failed sensor heater"]
                checks = [
                    "Check the heater fuse and the sensor connector",
                    "Measure heater resistance against the service spec once the circuit is intact",
                ]
            explanation = f"Oxygen sensor {where} ({role}) {kind}."
            found[code] = _entry(explanation, causes, checks)
    return found


def _evap_block() -> dict[str, dict]:
    cap = [
        "Loose, missing, or cracked gas-cap seal",
        "Split vapor hose or a loose hose at the purge or vent",
        "Stuck purge valve or vent solenoid",
    ]
    checks = [
        "Tighten the cap until it clicks, or replace the cap and o-ring",
        "Inspect the vapor hoses from the tank to the purge valve",
        "Listen or command the purge and vent only with a scan tool made for this car",
    ]
    specific = {
        "P0440": ("Evaporative emissions system fault.", cap, checks),
        "P0441": ("Purge flow is not what the computer commanded.", ["Purge valve stuck open or closed", "Blocked or disconnected purge hose", "Leak so large the flow test cannot pass"], checks),
        "P0442": ("Small evaporative leak.", ["Cracked gas-cap o-ring", "Small crack in a vapor hose", "Vent seal not closing"], checks),
        "P0443": ("Purge valve circuit fault.", ["Open or shorted purge-valve wiring", "Failed purge valve"], ["Check the connector and the fuse", "Do not pin the valve open with battery voltage unless the service procedure says to"]),
        "P0446": ("Evaporative vent control fault.", ["Vent solenoid stuck or unplugged", "Blocked vent hose", "Wiring fault at the vent"], checks),
        "P0452": ("Evaporative pressure sensor voltage is low.", ["Sensor unplugged or shorted to ground", "Wiring fault"], ["Check the connector before replacing the sensor"]),
        "P0453": ("Evaporative pressure sensor voltage is high.", ["Sensor shorted to power", "Failed sensor"], ["Check the connector and the reference voltage"]),
        "P0455": ("Large evaporative leak.", ["Cap off or the o-ring split", "Vapor hose disconnected", "Vent stuck open"], checks),
        "P0456": (
            "Very small evaporative leak. A cracked gas-cap o-ring is a common cause.",
            ["Cracked or flattened gas-cap o-ring", "Pin-hole in a vapor hose", "Vent seal weeping"],
            ["Replace or reseat the cap and clear the code", "Then inspect the hoses and the vent solenoid if the code returns"],
        ),
        "P0457": ("Evaporative leak consistent with the fuel cap being loose or off.", ["Cap not clicked", "Missing cap", "Cap seal torn"], ["Install the cap and turn it until it clicks", "Replace the cap if the seal is cracked"]),
    }
    found = {}
    for number in range(0x440, 0x458):
        code = f"P{number:04X}"
        if code in specific:
            explanation, causes, steps = specific[code]
        else:
            explanation = "Evaporative emissions system fault in the purge, vent, or leak-check circuit."
            causes, steps = cap, checks
        found[code] = _entry(explanation, causes, steps)
    return found


def _position_block(start: int, name: str) -> dict[str, dict]:
    causes = [
        f"Failed {name.lower()}",
        "Damaged wiring or a connector full of oil",
        "Tone wheel or reluctor damage, or incorrect air gap",
    ]
    checks = [
        "Check the connector and the harness where it flexes",
        "Look at the tone wheel and the sensor tip for metal debris",
        "Compare the signal while cranking before replacing the sensor",
    ]
    return _sensor_block(
        start,
        name,
        "A short to ground or a wide air gap can do this.",
        "A short to power or a sensor that is touching the wheel can do this.",
        causes,
        checks,
    )


def _build_catalog() -> dict[str, dict]:
    catalog: dict[str, dict] = {}
    catalog.update(_sensor_block(
        100,
        "Mass airflow sensor",
        "A torn intake boot or a sensor that is unplugged reads low.",
        "Oil on the element or a short to power reads high.",
        ["Dirty or oil-soaked sensor", "Split intake boot after the sensor", "Wiring fault"],
        ["Inspect the boot and clamps between the sensor and the throttle", "Clean only with maf-safe cleaner", "Compare grams per second at idle with a known-good reading for this engine"],
    ))
    catalog.update(_sensor_block(
        105,
        "Manifold pressure sensor",
        "A sensor stuck low looks like a closed throttle at all times.",
        "A stuck-high reading looks like the engine is under heavy load.",
        ["Failed MAP sensor", "Vacuum hose cracked or plugged", "Wiring fault"],
        ["Compare key-on reading with local barometric pressure", "Inspect the vacuum hose", "Watch the reading fall when the throttle snaps shut"],
    ))
    catalog.update(_sensor_block(
        110,
        "Intake air temperature sensor",
        "A low reading is a hot signal (the sensor resistance fell).",
        "A high reading is a cold signal, often an open circuit.",
        ["Failed sensor", "Open or shorted wiring", "Sensor installed in the wrong air stream"],
        ["Compare the reading with ambient air on a cold start", "Check the connector at the sensor"],
    ))
    catalog.update(_sensor_block(
        115,
        "Engine coolant temperature sensor",
        "A low reading means the computer thinks the engine is hotter than it is.",
        "A high reading means the computer thinks the engine is still cold.",
        ["Failed coolant sensor", "Low coolant at the sensor", "Wiring fault", "Thermostat stuck open, when the code is a rationality check"],
        ["Compare the gauge, the live coolant PID, and a thermometer on a cold start", "Top up coolant if the sensor is uncovered", "Do not replace the thermostat until the sensor reading is known to be honest"],
    ))
    catalog.update(_sensor_block(
        120,
        "Throttle position sensor",
        "A low reading is a closed-throttle signal that never rises.",
        "A high reading is a wide-open signal even at idle.",
        ["Worn throttle position sensor", "Throttle plate dirty or sticking", "Wiring fault"],
        ["Watch the percentage from closed to wide open. It should rise smoothly", "Clean the throttle body if the plate sticks", "Check the connector before replacing the sensor"],
    ))
    catalog["P0125"] = _entry(
        "The engine is not getting warm enough to enter closed-loop fuel control.",
        ["Thermostat stuck open", "Coolant sensor reading cold", "Very short trips in extreme cold"],
        ["Watch coolant temperature on a drive of at least 10 minutes", "Compare it with the thermostat rating, often about 185–195 F", "Confirm the coolant sensor before replacing the thermostat"],
    )
    catalog["P0128"] = _entry(
        "Coolant stays cooler than the thermostat should allow. A thermostat that is stuck open is a common cause.",
        ["Thermostat stuck open", "Coolant sensor biased cold", "Low coolant"],
        ["Record coolant from a cold start. It should reach about 185–210 F and stay there", "If the live reading never climbs but the heater is lukewarm, the thermostat is the first part to check", "If the reading is cold while the upper hose is hot, suspect the sensor"],
    )
    catalog.update(_o2_block())
    catalog["P0148"] = _entry(
        "Fuel delivery error. The computer saw a fuel-delivery problem that does not fit a single sensor code.",
        ["Low fuel pressure", "Injector fault", "Air in the fuel"],
        ["Check fuel pressure and the filter", "See whether a misfire or a lean code is stored with it"],
    )
    catalog["P0149"] = _entry(
        "Fuel timing error.",
        ["Injection timing", "Cam or crank signal", "High-pressure pump timing on a diesel"],
        ["Check crank and cam correlation", "Do not guess the pump timing without the service procedure"],
    )
    catalog["P0171"] = _entry(
        "Fuel system too lean on bank 1. The computer is adding fuel and still cannot keep up.",
        ["Vacuum leak or unmetered air after the airflow sensor", "Weak fuel pump or clogged filter", "Dirty or under-reading airflow sensor", "Leaking intake gasket or cracked hose"],
        ["Compare warm-idle total fuel trim with the trim at about 2,500 rpm. A leak is usually worse at idle", "Look and listen for vacuum leaks, then smoke-test if the trims stay high", "Check fuel pressure before replacing sensors"],
    )
    catalog["P0172"] = _entry(
        "Fuel system too rich on bank 1. The computer is pulling fuel out.",
        ["Leaking injector", "Fuel pressure regulator stuck high", "Exhaust leak or a sensor biased rich", "Oil-soaked airflow sensor over-reading"],
        ["See whether the negative trim is worst at idle (injector or regulator) or under load", "Check fuel pressure and whether it holds after shutdown", "Look for a stuck purge valve flooding the intake with vapor"],
    )
    catalog["P0174"] = _entry(
        "Fuel system too lean on bank 2.",
        ["Vacuum leak on bank 2", "Bank 2 airflow or intake leak", "Weak fuel delivery shared with bank 1"],
        ["Compare bank 1 and bank 2 trims. One bank points at a leak on that side", "If both banks are lean, check fuel pressure and the airflow sensor first"],
    )
    catalog["P0175"] = _entry(
        "Fuel system too rich on bank 2.",
        ["Leaking bank 2 injector", "Bank 2 sensor biased rich", "Shared high fuel pressure"],
        ["Compare the two banks", "Check fuel pressure if both banks are rich"],
    )
    for cylinder in range(0, 9):
        if cylinder == 0:
            explanation = "Misfire on more than one cylinder. Plugs, coils, a vacuum leak, or low fuel pressure are the usual places to start."
            causes = ["Worn plugs or coils on several cylinders", "Vacuum leak or low fuel pressure", "Incorrect timing or a mechanical fault"]
        else:
            explanation = f"Misfire detected on cylinder {cylinder}."
            causes = [f"Plug, coil, or injector for cylinder {cylinder}", "Low compression on that cylinder", "Vacuum leak near that runner"]
        catalog[f"P030{cylinder}"] = _entry(
            explanation,
            causes,
            [
                "Swap the coil with another cylinder and see whether the misfire moves",
                "Check the plug and the injector connector on that cylinder",
                "A random misfire plus high fuel trims points at unmetered air or low fuel pressure",
            ],
        )
    catalog["P0316"] = _entry(
        "Misfire during the first seconds after startup.",
        ["Flooded start or a weak battery crank", "Leaking injector", "Worn plugs"],
        ["Watch which cylinder counts up in the first 10 seconds", "Check cranking voltage and the plugs"],
    )
    catalog["P0087"] = _entry(
        "Fuel rail pressure is lower than the computer commanded.",
        ["Weak high-pressure pump or worn cam follower", "Clogged filter or weak in-tank pump", "Leaking injector or pressure sensor reading low"],
        ["Compare commanded and actual rail pressure at idle and under load", "On a direct-injection engine, inspect the cam follower before it wears through", "Check low-side pressure so a weak lift pump is not blamed on the high-pressure pump"],
    )
    catalog["P0088"] = _entry(
        "Fuel rail pressure is higher than commanded.",
        ["Pressure regulator or relief valve stuck", "Sensor biased high", "Return line restricted"],
        ["Compare commanded and actual pressure", "Do not crack a high-pressure line open to 'test' it"],
    )
    catalog["P0089"] = _entry(
        "Fuel pressure regulator performance fault.",
        ["Regulator stuck", "Debris in the regulator", "Sensor and regulator disagreeing"],
        ["Watch rail pressure while the commanded value changes", "Check the connector on the regulator"],
    )
    catalog.update(_sensor_block(
        190,
        "Fuel rail pressure sensor",
        "An unplugged sensor or a short to ground reads low and can command too much pressure.",
        "A short to power reads high.",
        ["Failed rail-pressure sensor", "Wiring fault", "Actual pressure outside the sensor range"],
        ["Compare the sensor with a mechanical gauge only if you have the adapter for this rail", "Check the connector first"],
    ))
    # P0190 is start 190, which covers P0190–P0194. The requested set is P0190–P0193.
    catalog.update(_position_block(335, "Crankshaft position sensor"))
    catalog.update(_position_block(340, "Camshaft position sensor, bank 1"))
    catalog.update(_position_block(345, "Camshaft position sensor, bank 2"))
    catalog.update(_sensor_block(
        325,
        "Knock sensor, bank 1",
        "A low signal can be an open circuit or a sensor that is loose.",
        "A high signal can be a short, or real knock.",
        ["Loose knock sensor", "Wiring rubbed through", "Real detonation from low octane or too much timing"],
        ["Torque the sensor to the service spec. Over-tightening kills it", "Listen for ping under load before blaming the sensor"],
    ))
    catalog.update(_sensor_block(
        330,
        "Knock sensor, bank 2",
        "A low signal can be an open circuit or a sensor that is loose.",
        "A high signal can be a short, or real knock.",
        ["Loose knock sensor", "Wiring fault", "Real detonation"],
        ["Check the mounting torque and the connector", "Compare with bank 1 under the same load"],
    ))
    catalog["P0400"] = _entry(
        "Exhaust gas recirculation flow fault.",
        ["EGR passages clogged with carbon", "EGR valve stuck", "Control solenoid fault"],
        ["See whether the valve moves when commanded", "Carbon in the passages is more common than a bad valve"],
    )
    catalog["P0401"] = _entry(
        "Exhaust gas recirculation flow is lower than expected.",
        ["Clogged EGR passages", "Valve not opening", "Faulty position sensor"],
        ["Look for carbon under the valve", "Command a small opening at idle. The engine should stumble if flow is real"],
    )
    catalog["P0402"] = _entry(
        "Exhaust gas recirculation flow is higher than expected.",
        ["Valve stuck open", "Position sensor biased", "Solenoid vent clogged"],
        ["A stuck-open valve causes a rough idle", "See if the pintle is off its seat with the connector unplugged"],
    )
    catalog["P0420"] = _entry(
        "Catalyst efficiency below threshold on bank 1. The downstream oxygen sensor looks too much like the upstream one.",
        ["Tired catalyst", "Misfire or a fuel-trim problem overheating the catalyst", "Exhaust leak ahead of the downstream sensor"],
        ["Fix misfires and fuel trims before replacing the converter", "Compare upstream and downstream switching. A good catalyst damps the downstream signal", "Look for an exhaust leak that lets extra air reach the downstream sensor"],
    )
    catalog["P0430"] = _entry(
        "Catalyst efficiency below threshold on bank 2.",
        ["Tired bank 2 catalyst", "Bank 2 misfire or trim problem", "Exhaust leak on bank 2"],
        ["Rule out misfires and trims on bank 2 first", "Compare the two oxygen sensors on that bank"],
    )
    catalog.update(_evap_block())
    catalog["P0505"] = _entry(
        "Idle control system fault.",
        ["Dirty throttle body", "Failed idle valve on a cable-throttle engine", "Vacuum leak"],
        ["Clean the throttle plate", "Look for a vacuum leak if idle is high", "On an electronic throttle, check for a separate throttle code before replacing parts"],
    )
    catalog["P0506"] = _entry(
        "Idle speed is lower than the computer commanded.",
        ["Dirty throttle body", "Binding throttle plate", "Low charging voltage"],
        ["Clean the throttle body and relearn idle if this car requires it", "Check for a heavy electrical load and low voltage at idle"],
    )
    catalog["P0507"] = _entry(
        "Idle speed is higher than commanded. A vacuum leak or a dirty throttle body are common causes.",
        ["Vacuum leak", "Throttle plate not closing", "Stuck purge valve"],
        ["Pinch vacuum hoses to see if idle falls", "Clean the throttle body", "Listen for a purge valve that clicks and stays open"],
    )
    catalog["P0016"] = _entry(
        "Crankshaft and camshaft correlation, bank 1. The two sensors do not agree on where the engine is.",
        ["Timing chain or belt jumped", "Cam or crank sensor tone wheel shifted", "Wrong sensor air gap"],
        ["Do not keep cranking a jumped-timing engine", "Confirm correlation with a scope or the cam/crank PIDs before replacing sensors"],
    )
    catalog["P0017"] = _entry(
        "Crankshaft and exhaust-camshaft correlation fault.",
        ["Exhaust cam timing jumped", "Cam sensor fault", "VVT solenoid stuck"],
        ["Check cam timing mechanically if the correlation count is large", "Inspect the VVT solenoid screen for debris"],
    )
    catalog["P0562"] = _entry(
        "System voltage is low while the engine is running.",
        ["Weak alternator", "Loose or corroded battery cables", "Battery that will not take a charge"],
        ["Measure voltage at the battery at warm idle and at 2,000 rpm. Charging is usually 13.2–15.2 V", "Check the grounds and the main cables before replacing the alternator"],
    )
    catalog["P0563"] = _entry(
        "System voltage is high while the engine is running.",
        ["Alternator regulator failed", "Sense wire open, so the alternator overcharges"],
        ["If running voltage is above about 15.2 V, the regulator is overcharging", "Do not keep driving. High voltage damages modules"],
    )
    catalog["P0700"] = _entry(
        "The transmission controller asked for the check-engine light. A more specific transmission code is usually stored with it.",
        ["Transmission fault stored in the other module", "Communication problem with the transmission controller"],
        ["Read codes from the transmission module, not only the engine module", "P0700 by itself rarely names the failed part"],
    )
    for code, explanation, causes, checks in (
        ("P0715", "Turbine speed sensor circuit fault.", ["Sensor or wiring", "Debris on the sensor"], ["Check the connector", "A missing turbine speed with engine speed present is this sensor"]),
        ("P0720", "Output speed sensor circuit fault.", ["Sensor or wiring", "Reluctor damage"], ["Check the connector at the transmission", "Compare output speed with vehicle speed"]),
        ("P0730", "Incorrect gear ratio.", ["Slipping clutches", "Low fluid", "Wrong speed-sensor reading"], ["Check fluid level and color", "See which gear the ratio goes wrong in"]),
        ("P0740", "Torque converter clutch circuit fault.", ["Solenoid wiring", "Converter clutch", "Fluid condition"], ["Check fluid first", "See whether lockup is commanded and whether slip falls"]),
        ("P0741", "Torque converter clutch stuck off or slipping.", ["Worn clutch", "Solenoid stuck", "Fluid breakdown"], ["Watch slip rpm when lockup is commanded"]),
        ("P0750", "Shift solenoid A circuit fault.", ["Solenoid winding", "Connector fluid intrusion"], ["Check the solenoid resistance and the connector"]),
        ("P0841", "Transmission fluid pressure sensor fault.", ["Sensor", "Low fluid", "Internal leak"], ["Check the fluid level", "Compare the sensor with commanded line pressure"]),
    ):
        catalog[code] = _entry(explanation, causes, checks)
    for code, explanation, causes, checks in (
        ("P2096", "Post-catalyst fuel trim too lean, bank 1.", ["Exhaust leak", "Lean mixture the upstream trim did not catch", "Downstream sensor biased"], ["Look for an exhaust leak", "Compare short-term trim with this code before replacing the catalyst"]),
        ("P2097", "Post-catalyst fuel trim too rich, bank 1.", ["Rich mixture", "Leaking injector", "Downstream sensor biased"], ["Check fuel trims and for a leaking injector"]),
        ("P2135", "Throttle position sensors disagree.", ["Sensor correlation", "Throttle body fault", "Wiring"], ["Watch both throttle tracks. They should move together", "An electronic throttle often needs the body, not one sensor"]),
        ("P2138", "Accelerator pedal sensors disagree.", ["Pedal sensor", "Wiring under the dash", "Water in the connector"], ["Watch both pedal tracks from closed to wide open"]),
        ("P2177", "Fuel system too lean off idle, bank 1.", ["Fuel delivery under load", "Air leak that shows up off idle", "Under-reading airflow sensor"], ["Compare idle trim with cruise trim", "Check fuel pressure under load"]),
        ("P2178", "Fuel system too rich off idle, bank 1.", ["High fuel pressure under load", "Leaking injector", "Purge vapor"], ["Check trims in cruise", "See if the rich trim follows a full tank or a hot restart"]),
        ("P2187", "Fuel system too lean at idle, bank 1.", ["Vacuum leak", "Low fuel pressure at idle", "Dirty airflow sensor"], ["A positive trim that improves at 2,500 rpm is the vacuum-leak pattern"]),
        ("P2188", "Fuel system too rich at idle, bank 1.", ["Leaking injector", "Purge valve stuck open", "High fuel pressure"], ["See if the rich condition clears as rpm rises"]),
        ("P2195", "Upstream oxygen sensor stuck lean, bank 1.", ["Sensor biased lean", "Real lean mixture", "Exhaust leak"], ["Compare the sensor with fuel trim. Both lean means a mixture problem"]),
        ("P2196", "Upstream oxygen sensor stuck rich, bank 1.", ["Sensor biased rich", "Real rich mixture"], ["Compare with fuel trim before replacing the sensor"]),
        ("P2270", "Downstream oxygen sensor stuck lean, bank 1.", ["Sensor", "Exhaust leak", "Catalyst"], ["Rule out an exhaust leak first"]),
        ("P2271", "Downstream oxygen sensor stuck rich, bank 1.", ["Sensor", "Rich mixture"], ["Check upstream trim before replacing the downstream sensor"]),
        ("P2279", "Intake air leak.", ["Vacuum leak", "Loose intake boot", "Brake booster or PCV leak"], ["This is the computer agreeing with a lean-at-idle trim pattern", "Smoke-test the intake"]),
    ):
        catalog[code] = _entry(explanation, causes, checks)
    for code, explanation in (
        ("U0001", "High-speed network bus fault."),
        ("U0073", "Communication bus off. A module stopped talking and the bus shut down."),
        ("U0100", "Lost communication with the engine controller."),
        ("U0101", "Lost communication with the transmission controller."),
        ("U0121", "Lost communication with the ABS controller."),
        ("U0140", "Lost communication with the body controller."),
        ("U0155", "Lost communication with the instrument cluster."),
        ("U0401", "Invalid data received from the engine controller."),
    ):
        catalog[code] = _entry(
            explanation,
            ["Low battery or charging voltage", "A module connector loose", "Chafed network wiring", "A module that is awake and pulling the bus down"],
            ["Check battery voltage and the main grounds first", "See which other modules still answer", "Inspect the connector at the module named by the code"],
        )
    return catalog


_CATALOG: dict[str, dict] | None = None


def catalog() -> dict[str, dict]:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = _build_catalog()
    return _CATALOG


_AREAS = {
    "0": "fuel and air metering",
    "1": "fuel and air metering",
    "2": "injector circuit",
    "3": "ignition or misfire",
    "4": "emission controls",
    "5": "idle control, vehicle speed, or an input switch",
    "6": "the powertrain computer or an output circuit",
    "7": "the transmission",
    "8": "the transmission",
    "9": "the transmission or a related module",
}


def _group_detail(code: str) -> dict:
    cleaned = (code or "").strip().upper()
    if len(cleaned) < 5 or cleaned[0] not in "PCBU" or not cleaned[1:].isalnum():
        return _entry(
            "This does not look like a standard diagnostic trouble code.",
            ["The text may be incomplete or mistyped."],
            ["Read the codes again and compare every letter and digit."],
        )
    prefix = cleaned[0]
    if prefix == "U":
        return _entry(
            f"{cleaned} is a network code. A module stopped communicating or sent data the others rejected.",
            ["Low system voltage", "Loose module connector", "Damaged network wiring", "A module holding the bus down"],
            ["Check battery and charging voltage", "See which modules still respond", "Inspect the connector at the module this code names"],
        )
    if prefix == "C":
        return _entry(
            f"{cleaned} is a chassis code, usually brakes, ABS, steering, or suspension.",
            ["Wheel-speed sensor or tone ring", "ABS or steering module wiring", "Low battery voltage during the fault"],
            ["Read the chassis module directly", "Inspect the wheel-speed harness at the wheel named by the code"],
        )
    if prefix == "B":
        return _entry(
            f"{cleaned} is a body code, usually lighting, climate, airbags, or an interior module.",
            ["Switch or sensor in that circuit", "Module connector", "Low voltage"],
            ["Match the code to this vehicle's body-module list", "Check the obvious switch, bulb, or connector first"],
        )
    area = _AREAS.get(cleaned[2], "the powertrain")
    if cleaned[1] in "13":
        explanation = (
            f"{cleaned} is a manufacturer-specific powertrain code in the {area} group. "
            "The exact definition depends on this vehicle."
        )
        checks = [
            "Match the exact code to this vehicle's service information",
            "Use the live data for that system (fuel trim, misfire counts, temperature, or line pressure) before replacing parts",
        ]
    elif cleaned[1] in "02":
        explanation = (
            f"{cleaned} is not in the offline list. It falls in the generic {area} group."
        )
        checks = [
            "Read freeze frame for the temperature, load, and fuel trim when it set",
            "Compare live data for that system with a known-good warm idle",
        ]
    else:
        explanation = f"{cleaned} is a powertrain code in the {area} group."
        checks = ["Match the code to this engine's service information."]
    causes = {
        "0": ["Air, fuel, or sensor fault in the metering system", "Vacuum leak or a biased airflow or pressure sensor"],
        "1": ["Air, fuel, or sensor fault in the metering system", "Vacuum leak or a biased airflow or pressure sensor"],
        "2": ["Injector wiring", "Failed injector", "A control circuit shorted or open"],
        "3": ["Ignition misfire", "Plug, coil, or injector on the cylinder named", "Low fuel pressure or a vacuum leak"],
        "4": ["Emission component (EVAP, EGR, catalyst, or oxygen sensor)", "An upstream misfire or trim problem"],
        "5": ["Idle control, speed sensor, or a switch input", "Vacuum leak or a dirty throttle body"],
        "6": ["Controller internal fault", "Output driver or its wiring"],
        "7": ["Transmission solenoid, speed sensor, or fluid", "A code stored in the transmission module"],
        "8": ["Transmission solenoid, speed sensor, or fluid", "A code stored in the transmission module"],
        "9": ["Transmission or module fault", "Communication with that module"],
    }.get(cleaned[2], ["A fault in this powertrain group"])
    return _entry(explanation, causes, checks)


def detail(code: str) -> dict:
    """Explanation, common causes, and first checks. Unknown codes use the SAE group."""
    cleaned = (code or "").strip().upper()
    known = catalog().get(cleaned)
    if known:
        return {"code": cleaned, "source": "catalog", **known}
    grouped = _group_detail(cleaned)
    return {"code": cleaned, "source": "group", **grouped}


def format_detail(info: dict) -> str:
    lines = [info.get("code") or "", "", info.get("explanation") or ""]
    lines.extend(["", "Common causes"])
    for cause in info.get("causes") or []:
        lines.append(f"- {cause}")
    lines.extend(["", "First checks"])
    for step in info.get("checks") or []:
        lines.append(f"- {step}")
    if info.get("source") == "group":
        lines.extend(["", "This code is not in the built-in list. The notes above follow its SAE group."])
    return "\n".join(lines)
