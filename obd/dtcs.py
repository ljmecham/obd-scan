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
