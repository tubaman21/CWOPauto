import os
import sys
import json
import math
import time
from datetime import datetime, timedelta, timezone

try:
    import requests
except ImportError:
    print("Error: The 'requests' library is required to run this script.")
    print("Please install it using: pip install requests")
    sys.exit(1)

# ==========================================
# CONFIGURATION & PARAMETERS
# ==========================================
DEBUG = True  # Set to True for verbose console logging & debug JSON output

OUTPUT_DIR = "placefiles"
OUTPUT_FILE = "cwop_observations.txt"
DEBUG_FILE = "debug_summary.json"

LAT_MIN, LAT_MAX = 42.5, 50.5
LON_MIN, LON_MAX = -97.5, -86.5

SYNOPTIC_API_URL = "https://api.synopticdata.com/v2/stations/timeseries"

# Standard METAR sprite sheets via jsDelivr CDN
WIND_BARB_ICON_URL = "http://grlevelx.redteamwx.com/10m_wind_barbs.png"
SKY_COVER_ICON_URL = "https://cdn.jsdelivr.net/gh/ktrue/metar-placefile@master/cloudcover_new.png"

LOOKBACK_HOURS = 6

NETWORK_THRESHOLDS = {
    "RAWS": 999,
    "MnDOT": 100,
    "WisDOT": 100,
    "DOT": 100,
    "Union Pacific": 80,
    "Wisconet": 80,
    "Xcel Energy": 80,
    "Mesonet": 80,
    "WeatherXM": 60,
    "CWOP": 60
}

NETWORK_ORDER = ["RAWS", "MnDOT", "WisDOT", "DOT", "Union Pacific", "Wisconet", "Xcel Energy", "Mesonet", "WeatherXM", "CWOP"]

# Suffixes typically assigned to Hydro, C-MAN, and River/Marine sites
NLI_HYDRO_SUFFIXES = ("M5", "W3", "I4", "N6", "S2", "M4")

# Network IDs explicitly designated for hydrology/water level telemetry by Synoptic
HYDRO_MNET_IDS = {
    "128",  # USGS River Gages
    "130",  # NWS Hydro / HADS
    "180",  # US Army Corps of Engineers (USACE)
    "208",  # USBR Hydro
    "236",  # CoCoRaHS
}

# Key terms wrapped in spaces to target water-only gauge metadata safely
HYDRO_NAME_KEYWORDS = (
    " RIVER ", " CREEK ", " STREAM ", " LAKE ", " POND ", 
    " RESERVOIR ", " DAM ", " GAGE ", " DRAIN ", " FLUME ", " CANAL ", " HARBOR ", " PIER "
)

# Deduplicated WisDOT station identifiers
WISDOT_STATIONS = {
    "ABBW3", "BRVW3", "CABW3", "CHKW3", "CMAW3", "DICW3", "DODW3", "ECRW3",
    "EKNW3", "FIFW3", "FNDW3", "GRAW3", "JAKW3", "MCOW3", "MNRW3", "MTSW3",
    "PIVW3", "STNW3", "SUPW3", "TMAW3", "TOWW3", "WDFW3", "WI019", "WI042",
    "WI054", "WI055", "WI058", "WI061", "WI062", "WI067", "WI073", "WI074",
    "WI077", "WI078", "WI082", "WI084", "WI086", "WI087", "WI090", "WI103",
    "WI106", "WI110", "WI111", "WI113", "WI117", "WI125", "WI127", "WI137",
    "WI138", "WI141", "WI148", "WI150", "WI151", "WI153", "WI168", "WI169",
    "WI170"
}

# Explicitly Whitelisted stations bypass hydro/marine suffix checks
WHITELIST_STATIONS = {
    "DW8249", "D8249", "EW9591", "E9591", "D6222", "DW6222", 
    "RWIS-16-0048", "HWDW3", "MRZW3", "SILW3", "WXM6382", "WXM-6382", "WXM_6382", "DW6382",
    "WSHW3", "GDNW3", "SMRW3", "PLPW3", "DMLW3", "LDYW3", "LNDW3", "AFWW3",
    "GW2943", "G2943", "DW2470", "D2470", "KB0BDN-13", "SEAM5"
} | WISDOT_STATIONS

# Explicitly hidden/blacklisted station IDs
BLACKLIST_STATIONS = {
    "G1059", "FW9531"
}

STATION_MAP = {
    "D8249": "DW8249",
    "E9591": "EW9591",
    "F9531": "FW9531",
    "D6222": "DW6222",
    "G2943": "GW2943",
    "D2470": "DW2470"
}

STATION_COORDINATE_OVERRIDES = {
    "DW8249": (46.212833, -93.379833),
    "D8249":  (46.212833, -93.379833),
    "D6222":  (46.778900, -90.789797),
    "DW6222": (46.778900, -90.789797)
}

# ==========================================
# UTILITY HELPER FUNCTIONS
# ==========================================
def normalize_pressure_to_mb(val):
    if val is None or math.isnan(val) or val <= 0:
        return None
    try:
        val = float(val)
        if val > 50000:                   # Pascals (Pa)
            val /= 100.0
        elif 2800.0 <= val <= 3200.0:     # Hundredths of inHg
            val = (val / 100.0) * 33.8639
        elif 27.0 <= val <= 32.5:         # Standard inHg
            val *= 33.8639
        elif 8000.0 <= val <= 11000.0:    # Hundredths of hPa
            val /= 10.0
        
        return val if 920.0 <= val <= 1050.0 else None
    except Exception:
        return None

def station_pressure_to_slp(station_press_mb, elev_meters, temp_c=15.0):
    if station_press_mb is None or elev_meters is None or elev_meters < 0:
        return None
    try:
        temp_k = (temp_c if temp_c is not None else 15.0) + 273.15
        factor = math.exp((0.034163 * elev_meters) / temp_k)
        slp = station_press_mb * factor
        return slp if 920.0 <= slp <= 1050.0 else None
    except Exception:
        return None

def sanitize_slp(pressure_mb):
    if pressure_mb is None or math.isnan(pressure_mb) or not (950.0 <= pressure_mb <= 1050.0):
        return "M"
    try:
        val = int(round(pressure_mb * 10))
        return str(val)[-3:]
    except Exception:
        return "M"

def format_precip_str(precip_in):
    if precip_in is None or math.isnan(precip_in) or precip_in < 0.01:
        return None
    return f"{precip_in:.2f}".lstrip('0') if precip_in < 1.0 else f"{precip_in:.2f}"

def format_visibility_str(vis_val):
    if vis_val is None or math.isnan(vis_val) or vis_val < 0:
        return None
    try:
        vis = float(vis_val)
        if vis > 50.0:
            vis *= 0.000621371
            
        if vis <= 0.125: return "1/8"
        elif vis <= 0.25: return "1/4"
        elif vis <= 0.5: return "1/2"
        elif vis <= 0.75: return "3/4"
        elif vis < 10.0: return f"{vis:.1f}".rstrip('0').rstrip('.')
        else: return "10"
    except Exception:
        return None

def calculate_dewpoint_f(temp_f, rh_percent):
    if temp_f is None or rh_percent is None or rh_percent <= 0:
        return None
    try:
        rh_clamped = max(rh_percent, 0.1)
        temp_c = (temp_f - 32) * 5 / 9
        a, b = 17.625, 243.04
        alpha = ((a * temp_c) / (b + temp_c)) + math.log(rh_clamped / 100.0)
        dew_c = (b * alpha) / (a - alpha)
        return int(round((dew_c * 9 / 5) + 32))
    except Exception:
        return None

def get_wind_barb_index(speed_knots, direction_deg):
    if speed_knots is None or speed_knots < 3 or direction_deg is None:
        return 0, 0
    idx = max(1, min(26, int(round(speed_knots / 5.0)) + 1))
    return idx, int(direction_deg)

def get_sky_cover_icon(cloud_cov_str):
    return 5

def get_obs_val(observations, var_prefixes, index):
    for key, values in observations.items():
        if any(prefix in key for prefix in var_prefixes):
            if isinstance(values, list) and index < len(values):
                val = values[index]
                if val is not None:
                    try:
                        fval = float(val)
                        if not math.isnan(fval):
                            return fval
                    except (ValueError, TypeError):
                        continue
    return None

def get_best_slp(observations, index, elev_meters, temp_c):
    raw_p = get_obs_val(observations, ["sea_level_pressure", "altimeter"], index)
    if raw_p is not None:
        p_mb = normalize_pressure_to_mb(raw_p)
        if p_mb and 950.0 <= p_mb <= 1050.0:
            return p_mb

    stn_p = get_obs_val(observations, ["pressure", "barometric_pressure"], index)
    if stn_p is not None:
        p_mb = normalize_pressure_to_mb(stn_p)
        if p_mb:
            if p_mb >= 950.0:
                return p_mb
            return station_pressure_to_slp(p_mb, elev_meters, temp_c)

    return None

def get_pressure_tendency_str(observations, target_idx, timestamps, elev_meters, temp_c):
    current_p = get_best_slp(observations, target_idx, elev_meters, temp_c)
    if current_p is None or not timestamps or target_idx >= len(timestamps):
        return "N/A"

    try:
        latest_dt = datetime.strptime(timestamps[target_idx], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        target_dt = latest_dt - timedelta(hours=3)
        
        best_idx = None
        best_diff = None
        for i, ts in enumerate(timestamps):
            if i == target_idx:
                continue
            dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            diff = abs((dt - target_dt).total_seconds())
            if diff <= 3600:
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_idx = i

        if best_idx is not None:
            past_p = get_best_slp(observations, best_idx, elev_meters, temp_c)
            if past_p is not None:
                diff_mb = current_p - past_p
                sign = "+" if diff_mb >= 0 else ""
                return f"{sign}{diff_mb:.1f}mb/3hr"
    except Exception:
        pass

    return "N/A"

def get_max_gust_1h(observations, target_idx, timestamps):
    if not timestamps or target_idx >= len(timestamps):
        return "N/A"
    try:
        latest_dt = datetime.strptime(timestamps[target_idx], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        start_dt = latest_dt - timedelta(hours=1)
        max_gust_ms = None
        max_gust_time_str = None

        for i, ts in enumerate(timestamps):
            dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if start_dt <= dt <= latest_dt:
                g_ms = get_obs_val(observations, ["wind_gust"], i)
                if g_ms is not None:
                    if max_gust_ms is None or g_ms > max_gust_ms:
                        max_gust_ms = g_ms
                        max_gust_time_str = dt.strftime("%H:%MZ")

        if max_gust_ms is not None:
            max_gust_mph = int(round(max_gust_ms * 2.23694))
            return f"{max_gust_mph}MPH @ {max_gust_time_str}" if max_gust_time_str else f"{max_gust_mph}MPH"
    except Exception:
        pass

    return "N/A"

def clean_rain_value_to_inches(val):
    if val is None or math.isnan(val) or val < 0:
        return 0.0
    try:
        val = float(val)
        if 0.254 <= val < 100.0:
            return val * 0.0393701
        elif val >= 100.0:
            return val / 100.0
        return val
    except Exception:
        return 0.0

def get_downsampled_indices(timestamps):
    """
    Downsamples timestamps to roughly 15-minute intervals,
    always including the absolute latest observation index.
    """
    if not timestamps:
        return []
    
    selected_indices = []
    seen_buckets = set()
    latest_idx = len(timestamps) - 1

    for idx, ts_str in enumerate(timestamps):
        try:
            dt = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            bucket_key = (dt.year, dt.month, dt.day, dt.hour, dt.minute // 15)
            
            if bucket_key not in seen_buckets or idx == latest_idx:
                seen_buckets.add(bucket_key)
                selected_indices.append(idx)
        except Exception:
            continue

    return selected_indices

# ==========================================
# MAIN IMPLEMENTATION LOGIC
# ==========================================
def main():
    start_time = time.time()
    print("Initializing dynamic telemetry download routine from Synoptic Networks...")
    
    api_token = os.environ.get("SYNOPTIC_API_TOKEN")
    if not api_token:
        print("Error: SYNOPTIC_API_TOKEN environment variable is missing!")
        sys.exit(1)
    
    run_time = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    
    api_params = {
        "token": api_token,
        "bbox": f"{LON_MIN},{LAT_MIN},{LON_MAX},{LAT_MAX}",
        "vars": "air_temp,dew_point_temperature,relative_humidity,wind_speed,wind_direction,wind_gust,sea_level_pressure,altimeter,pressure,visibility,precip_accum,precip_accum_one_hour,precip_accum_24_hour",
        "varsoperator": "OR",
        "recent": LOOKBACK_HOURS * 60,
        "obtimezone": "UTC",
        "output": "json",
        "extra": "metadata,mnet,sensor_variables"
    }
    
    # Debug metrics container
    debug_stats = {
        "raw_stations_received": 0,
        "wisdot_raw_stations": [],
        "blacklisted_stations": [],
        "duplicate_stations_skipped": [],
        "hydro_marine_filtered": [],
        "no_weather_sensors_filtered": [],
        "processed_stations": {},
        "total_objects_written": 0,
        "rain_points_count": 0,
        "execution_time_seconds": 0.0
    }

    # Retry loop for transient Synoptic outages / rate limits
    data = None
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            response = requests.get(SYNOPTIC_API_URL, params=api_params, timeout=25)
            if response.status_code == 200:
                data = response.json()
                break
            else:
                print(f"Attempt {attempt}/{max_retries}: Synoptic HTTP {response.status_code}. Retrying...")
        except Exception as e:
            print(f"Attempt {attempt}/{max_retries}: Network exception ({e}). Retrying...")
        
        time.sleep(5 * attempt)

    if not data:
        print("Warning: Unable to retrieve Synoptic data after retries. Proceeding gracefully with empty Synoptic payload.")
        data = {}

    response_code = data.get("SUMMARY", {}).get("RESPONSE_CODE") or data.get("RESPONSE_CODE")
    if response_code and response_code != 1:
        error_msg = data.get("SUMMARY", {}).get("RESPONSE_MESSAGE") or data.get("RESPONSE_MESSAGE")
        print(f"Warning: Synoptic API Error Code [{response_code}]: {error_msg}")

    network_blocks = {}
    seen_stations = set()
    rain_counter = 0

    if "STATION" in data and data["STATION"]:
        debug_stats["raw_stations_received"] = len(data["STATION"])
        if DEBUG:
            print(f"[DEBUG] Raw station records retrieved from Synoptic API: {len(data['STATION'])}")

        for station in data["STATION"]:
            raw_stid = station.get("STID", "UNKNOWN").upper()
            
            if len(raw_stid) == 5 and raw_stid[0] in ['C', 'E', 'F', 'G', 'D', 'A', 'K'] and raw_stid[1:].isdigit():
                mapped_stid = f"{raw_stid[0]}W{raw_stid[1:]}"
            else:
                mapped_stid = raw_stid

            stid = STATION_MAP.get(raw_stid, STATION_MAP.get(mapped_stid, mapped_stid))

            mnet_id = str(station.get("MNET_ID", ""))
            mnet_short = str(station.get("MNET_SHORTNAME", "")).upper()
            mnet_name = str(station.get("MNET_NAME", "")).upper()

            is_wisdot = (
                mnet_id in ["67", "173"] 
                or any(kw in mnet_short for kw in ["WISDOT", "WI_DOT", "WIS_DOT", "RWIS"]) 
                or "WISCONSIN DOT" in mnet_name 
                or stid.startswith(("WIDOT", "RWIS", "WIRT"))
                or raw_stid.startswith(("WIDOT", "RWIS", "WIRT"))
                or (len(stid) == 5 and stid.startswith("WI") and stid[2:].isdigit())
                or (len(raw_stid) == 5 and raw_stid.startswith("WI") and raw_stid[2:].isdigit())
                or stid in WISDOT_STATIONS
                or raw_stid in WISDOT_STATIONS
            )
            wisdot_debug_entry = None
            if is_wisdot:
                wisdot_debug_entry = {
                    "raw_stid": raw_stid,
                    "mapped_stid": stid,
                    "name": station.get("NAME", ""),
                    "mnet_id": mnet_id,
                    "mnet_short": mnet_short,
                    "mnet_name": mnet_name,
                    "status": "pending"
                }
                debug_stats["wisdot_raw_stations"].append(wisdot_debug_entry)

            if raw_stid in BLACKLIST_STATIONS or stid in BLACKLIST_STATIONS:
                debug_stats["blacklisted_stations"].append(stid)
                if wisdot_debug_entry:
                    wisdot_debug_entry["status"] = "filtered: blacklisted"
                continue

            if stid in seen_stations or raw_stid in seen_stations:
                debug_stats["duplicate_stations_skipped"].append(stid)
                if wisdot_debug_entry:
                    wisdot_debug_entry["status"] = "filtered: duplicate"
                continue
            seen_stations.add(stid)
            seen_stations.add(raw_stid)

            if (
                mnet_id == "64" 
                or "UNION PACIFIC" in mnet_name 
                or "UNION PACIFIC" in mnet_short 
                or "UPRR" in mnet_short
                or stid.startswith("UP")
            ):
                mnet = "Union Pacific"
            elif stid.startswith("XL") or "XCEL" in mnet_short or "XCEL" in mnet_name:
                mnet = "Xcel Energy"
            elif (
                stid.startswith(("WXM", "WXM-", "WXM_")) 
                or "WEATHERXM" in mnet_name 
                or "WEATHERXM" in mnet_short
            ):
                mnet = "WeatherXM"
            elif (
                mnet_id == "280"
                or "WISCONET" in mnet_short 
                or "WISCONET" in mnet_name 
                or "WISCONSIN ENVIRONMENTAL MESONET" in mnet_name
                or "WISCONSIN MESONET" in mnet_name
                or stid.startswith(("WCN", "WISC"))
            ):
                mnet = "Wisconet"
            elif (
                mnet_id == "2" 
                or "RAWS" in mnet_short 
                or stid in [
                    "SILW3", "HWDW3", "MRZW3", "WSHW3", "GDNW3", 
                    "SMRW3", "PLPW3", "DMLW3", "LDYW3", "LNDW3", "AFWW3"
                ]
            ):
                mnet = "RAWS"
            elif (
                mnet_id in ["67", "173"] 
                or any(kw in mnet_short for kw in ["WISDOT", "WI_DOT", "WIS_DOT", "RWIS"]) 
                or "WISCONSIN DOT" in mnet_name 
                or stid.startswith(("WIDOT", "RWIS", "WIRT"))
                or (len(stid) == 5 and stid.startswith("WI") and stid[2:].isdigit())
                or (len(raw_stid) == 5 and raw_stid.startswith("WI") and raw_stid[2:].isdigit())
                or stid in WISDOT_STATIONS
                or raw_stid in WISDOT_STATIONS
            ):
                mnet = "WisDOT"
            elif (
                raw_stid in WHITELIST_STATIONS
                or stid in WHITELIST_STATIONS
                or mnet_id == "153" 
                or "CWOP" in mnet_short 
                or "CWOP" in mnet_name
                or stid.startswith(("DW", "CW", "EW", "FW", "GW"))
                or "-" in stid
                or (len(stid) == 5 and stid[0] in ['C', 'E', 'F', 'G', 'W', 'A', 'D', 'K'] and stid[1:].isdigit())
            ):
                mnet = "CWOP"
            elif mnet_id in ["66", "172"] or any(k in mnet_short for k in ["MNDOT", "MN_DOT"]) or "MINNESOTA DOT" in mnet_name or stid.startswith("MN"):
                mnet = "MnDOT"
            elif "DOT" in mnet_short or "DOT" in mnet_name:
                mnet = "DOT"
            elif mnet_short and mnet_short != "UNKNOWN":
                mnet = mnet_short
            else:
                mnet = "Mesonet"

            if raw_stid not in WHITELIST_STATIONS and stid not in WHITELIST_STATIONS:
                filter_reason = None
                if mnet_id == "1" or mnet_short in ["NWS/FAA", "ASOS", "AWOS"]:
                    filter_reason = "ASOS/AWOS station"
                elif mnet_id in HYDRO_MNET_IDS or mnet_short in ["HADS", "USGS", "USACE", "NWS-HYDRO", "COOP"]:
                    filter_reason = "Hydrological Network ID"
                else:
                    padded_name = f" {mnet_name} "
                    if any(kw in padded_name for kw in HYDRO_NAME_KEYWORDS):
                        filter_reason = "Hydro name keyword match"
                    elif stid.startswith("NDBC") or (len(stid) == 5 and stid.isdigit()):
                        filter_reason = "Marine/NDBC format"
                    elif mnet not in ["RAWS", "WisDOT"] and (stid.endswith(NLI_HYDRO_SUFFIXES) or raw_stid.endswith(NLI_HYDRO_SUFFIXES)):
                        filter_reason = "Hydro suffix match"

                if filter_reason:
                    debug_stats["hydro_marine_filtered"].append({"stid": stid, "reason": filter_reason})
                    if wisdot_debug_entry:
                        wisdot_debug_entry["status"] = f"filtered: {filter_reason}"
                    continue

                if mnet not in ["CWOP", "RAWS", "Xcel Energy", "Wisconet", "Union Pacific", "WeatherXM"] and mnet_id != "2":
                    sensor_keys = set(station.get("SENSOR_VARIABLES", {}).keys())
                    has_weather_sensors = any(
                        v in sensor_keys for v in ["air_temp", "wind_speed", "relative_humidity"]
                    )
                    if not has_weather_sensors:
                        debug_stats["no_weather_sensors_filtered"].append(stid)
                        if wisdot_debug_entry:
                            wisdot_debug_entry["status"] = "filtered: no_weather_sensors"
                        continue
            
            try:
                lat = float(station.get("LATITUDE"))
                lon = float(station.get("LONGITUDE"))
            except (TypeError, ValueError):
                if wisdot_debug_entry:
                    wisdot_debug_entry["status"] = "filtered: invalid_coordinates"
                continue

            elev_meters = None
            raw_elev = station.get("ELEVATION")
            if raw_elev is not None:
                try:
                    elev_meters = float(raw_elev) * 0.3048
                except (ValueError, TypeError):
                    pass

            if stid in STATION_COORDINATE_OVERRIDES:
                lat, lon = STATION_COORDINATE_OVERRIDES[stid]
            elif raw_stid in STATION_COORDINATE_OVERRIDES:
                lat, lon = STATION_COORDINATE_OVERRIDES[raw_stid]
                
            observations = station.get("OBSERVATIONS", {})
            timestamps = observations.get("date_time", [])

            if not timestamps:
                if wisdot_debug_entry:
                    wisdot_debug_entry["status"] = "filtered: no_timestamps"
                continue

            if wisdot_debug_entry:
                wisdot_debug_entry["status"] = f"accepted (assigned mnet: {mnet})"

            target_indices = get_downsampled_indices(timestamps)
            station_objects_count = 0

            for i, obs_idx in enumerate(target_indices):
                ts_str = timestamps[obs_idx]

                try:
                    dt_ob = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    
                    # Start window right at observation time
                    start_range = dt_ob.strftime("%Y-%m-%dT%H:%M:%SZ")
                    
                    # End window right at the next downsampled frame time.
                    # For the MOST RECENT observation, extend end_range 24 hours out so it never expires!
                    if i + 1 < len(target_indices):
                        next_obs_idx = target_indices[i + 1]
                        next_dt = datetime.strptime(timestamps[next_obs_idx], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                        end_range = next_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                    else:
                        end_range = (dt_ob + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")

                    ob_time_str = dt_ob.strftime("%Y-%m-%d %H:%M UTC")
                except Exception:
                    continue

                temp_c = get_obs_val(observations, ["air_temp"], obs_idx)
                dew_c = get_obs_val(observations, ["dew_point"], obs_idx)
                rh_pct = get_obs_val(observations, ["relative_humidity"], obs_idx)
                speed_ms = get_obs_val(observations, ["wind_speed"], obs_idx)
                gust_ms = get_obs_val(observations, ["wind_gust"], obs_idx)
                wind_dir = get_obs_val(observations, ["wind_direction"], obs_idx)
                raw_vis = get_obs_val(observations, ["visibility", "vis"], obs_idx)

                temp_f = int(round((temp_c * 9/5) + 32)) if temp_c is not None else None
                dew_f = int(round((dew_c * 9/5) + 32)) if dew_c is not None else None

                if dew_f is None and temp_f is not None and rh_pct is not None:
                    dew_f = calculate_dewpoint_f(temp_f, rh_pct)

                speed_mph = int(round(speed_ms * 2.23694)) if speed_ms is not None else 0
                gust_mph = int(round(gust_ms * 2.23694)) if gust_ms is not None else None
                speed_kt = int(round(speed_ms * 1.94384)) if speed_ms is not None else 0

                slp_mb = get_best_slp(observations, obs_idx, elev_meters, temp_c)
                p_tend_str = get_pressure_tendency_str(observations, obs_idx, timestamps, elev_meters, temp_c)
                max_gust_1h_str = get_max_gust_1h(observations, obs_idx, timestamps)
                vis_str = format_visibility_str(raw_vis)

                raw_p1h = get_obs_val(observations, ["precip_accum_one_hour"], obs_idx)
                raw_p24h = get_obs_val(observations, ["precip_accum_24_hour"], obs_idx)

                p1h_in = clean_rain_value_to_inches(raw_p1h) if raw_p1h is not None else 0.0
                p24h_in = clean_rain_value_to_inches(raw_p24h) if raw_p24h is not None else 0.0

                p1h_str = format_precip_str(p1h_in)
                p24h_str = format_precip_str(p24h_in)

                if p1h_str and obs_idx == len(timestamps) - 1:
                    rain_counter += 1

                sky_code = get_obs_val(observations, ["cloud_layer_1_code"], obs_idx)

                # Quality Control Bounds
                if temp_f is not None and (temp_f < -50 or temp_f > 130): temp_f = None
                if dew_f is not None and (dew_f < -60 or dew_f > 100): dew_f = None
                if temp_f is not None and dew_f is not None and dew_f > temp_f: dew_f = None

                slp_str = sanitize_slp(slp_mb)
                sky_icon_idx = get_sky_cover_icon(sky_code)

                tf_display = f"{temp_f}" if temp_f is not None else "M"
                df_display = f"{dew_f}" if dew_f is not None else "M"
                rh_display = f"{int(round(rh_pct))}%" if rh_pct is not None and not math.isnan(rh_pct) else "M"
                wind_dir_display = int(wind_dir) if wind_dir is not None else 0

                color_temp = "255 100 100"
                color_dew  = "100 255 100"
                color_slp  = "255 255 255"
                color_rain = "0 255 255"
                color_gust = "255 255 0"

                max_wind_mph = gust_mph if gust_mph is not None else speed_mph

                if max_wind_mph >= 45:
                    color_temp = "255 50 255"
                elif max_wind_mph >= 35:
                    color_temp = "255 200 0"

                has_gust = (
                    gust_mph is not None 
                    and gust_mph >= 12 
                    and gust_mph > (speed_mph + 3)
                )

                wind_display = f"{wind_dir_display:03d}@{speed_mph}G{gust_mph}MPH" if has_gust else f"{wind_dir_display:03d}@{speed_mph}MPH"

                p1h_hover = f"{p1h_str}\"" if p1h_str else "0.00\""
                p24h_hover = f"{p24h_str}\"" if p24h_str else "0.00\""
                vis_hover = f"{vis_str}SM" if vis_str else "N/A"

                hover_text = (
                    f"Obs Time: {ob_time_str} | Station: {stid} | Type: {mnet} | "
                    f"Temp: {tf_display}F | Dewpt: {df_display}F | RH: {rh_display} | Wind: {wind_display} | "
                    f"Peak Gust 1hr: {max_gust_1h_str} | Vis: {vis_hover} | SLP: {f'{slp_mb:.1f}' if slp_mb else 'M'}mb | "
                    f"Pres Tend: {p_tend_str} | Rain 1hr: {p1h_hover} | Rain 24hr: {p24h_hover}"
                )

                station_lines = []
                station_lines.append(f"TimeRange: {start_range} {end_range}")
                station_lines.append(f"Object: {lat:.5f},{lon:.5f}")

                if speed_kt >= 3 and wind_dir is not None:
                    barb_val, rot_angle = get_wind_barb_index(speed_kt, wind_dir)
                    if barb_val > 0:
                        station_lines.append("  Color: 255 255 255")
                        station_lines.append(f'  Icon: 0,0,{rot_angle},1,{barb_val},1.25, ""')

                station_lines.append("  Color: 255 255 255")
                station_lines.append(f'  Icon: 0,0,0,2,{sky_icon_idx}, "{hover_text}"')

                if tf_display != "M":
                    station_lines.append(f"  Color: {color_temp}")
                    station_lines.append(f'  Text: -16, 12, 1, "{tf_display}"')

                if raw_vis is not None and vis_str:
                    try:
                        v_num = float(raw_vis)
                        if v_num > 50.0: v_num *= 0.000621371
                        color_vis = "255 0 255" if v_num <= 1.0 else ("255 255 0" if v_num <= 3.0 else "180 180 180")

                        station_lines.append(f"  Color: {color_vis}")
                        station_lines.append(f'  Text: -32, 0, 1, "{vis_str}"')
                    except Exception:
                        pass

                if slp_str != "M":
                    station_lines.append(f"  Color: {color_slp}")
                    station_lines.append(f'  Text: 16, 12, 1, "{slp_str}"')

                if df_display != "M":
                    station_lines.append(f"  Color: {color_dew}")
                    station_lines.append(f'  Text: -16, -12, 1, "{df_display}"')

                if p1h_str:
                    station_lines.append(f"  Color: {color_rain}")
                    station_lines.append(f'  Text: 16, -12, 1, "{p1h_str}"')

                if has_gust:
                    station_lines.append(f"  Color: {color_gust}")
                    station_lines.append(f'  Text: 0, -20, 1, "G{gust_mph}"')

                station_lines.append("End:")
                station_lines.append("")

                if station_lines:
                    network_blocks.setdefault(mnet, []).extend(station_lines)
                    station_objects_count += 1

            debug_stats["processed_stations"][stid] = {
                "mnet": mnet,
                "raw_timestamps": len(timestamps),
                "downsampled_frames": station_objects_count
            }

    header_lines = [
        "; Created by: Bryan J. Howell and Gemini",
        "; Last Updated: 11/28/26",
        f'Title: CWOP Surface Observations ({run_time})',
        "Refresh: 5",
        f'IconFile: 1, 30, 30, 15, 29, "{WIND_BARB_ICON_URL}"',
        f'IconFile: 2, 15, 15, 8, 8, "{SKY_COVER_ICON_URL}"',
        "Font: 1, 11, 400, 0",
        ""
    ]

    body_lines = []
    processed_nets = set()
    total_objects = 0

    for net in NETWORK_ORDER:
        if net in network_blocks:
            threshold = NETWORK_THRESHOLDS.get(net, 60)
            body_lines.append(f"; --- Network: {net} (Threshold: {threshold} NM) ---")
            body_lines.append(f"Threshold: {threshold}\n")
            body_lines.extend(network_blocks[net])
            processed_nets.add(net)
            total_objects += network_blocks[net].count("End:")

    for net, lines in network_blocks.items():
        if net not in processed_nets:
            threshold = NETWORK_THRESHOLDS.get(net, 60)
            body_lines.append(f"; --- Network: {net} (Threshold: {threshold} NM) ---")
            body_lines.append(f"Threshold: {threshold}\n")
            body_lines.extend(lines)
            total_objects += lines.count("End:")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    full_output_path = os.path.join(OUTPUT_DIR, OUTPUT_FILE)
    temp_output_path = full_output_path + ".tmp"
    
    with open(temp_output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(header_lines + body_lines))
        f.flush()
        os.fsync(f.fileno())
        
    os.replace(temp_output_path, full_output_path)
        
    elapsed = round(time.time() - start_time, 2)
    debug_stats["total_objects_written"] = total_objects
    debug_stats["rain_points_count"] = rain_counter
    debug_stats["execution_time_seconds"] = elapsed

    print(f"Success! Processed dataset in {elapsed}s.")
    print(f"Active stations processed: {len(debug_stats['processed_stations'])} | Total placefile frames compiled: {total_objects}")
    print(f"Found {rain_counter} stations with recent measurable rainfall (>=0.01\").")
    print(f"Destination file compiled: {full_output_path}")

    if DEBUG:
        print(f"[DEBUG] WisDOT stations received from Synoptic ({len(debug_stats['wisdot_raw_stations'])}):")
        for w in debug_stats["wisdot_raw_stations"]:
            print(f"  - {w['raw_stid']} (mapped: {w['mapped_stid']}, mnet_id: {w['mnet_id']}, mnet_short: {w['mnet_short']}) -> {w['status']}")
        debug_json_path = os.path.join(OUTPUT_DIR, DEBUG_FILE)
        with open(debug_json_path, "w", encoding="utf-8") as df:
            json.dump(debug_stats, df, indent=2)
        print(f"[DEBUG] Diagnostic summary exported to: {debug_json_path}")

if __name__ == "__main__":
    main()
