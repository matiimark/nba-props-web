import json
import os
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from nba_api.stats.endpoints import scoreboardv3, playergamelog, commonteamroster
from nba_api.stats.static import teams

TEMPORADA_ACTUAL = "2026-27"
MAX_JUGADORES_POR_EQUIPO = 17
MIN_MINUTOS_PROMEDIO = 12.0

# Filtro anti-lesionados y jugadores no disponibles
BAJAS_HOY = {
    # Ejemplos: "jayson tatum", "trae young"
}
MAX_DIAS_SIN_JUGAR = 6
MIN_MINUTOS_ULTIMOS_3 = 10.0
MIN_MINUTOS_ULTIMO_JUEGO = 5.0

# Solo estas estadísticas consultan líneas reales
STATS_CON_LINEA_REAL = {"PTS", "REB", "AST", "FG3M", "PA", "PRA", "RA", "TOV"}

ODDS_API_BASE = "https://api.the-odds-api.com/v4"
ODDS_API_SPORT = "basketball_nba"
ODDS_API_REGIONS = "us"
ODDS_API_MARKETS = [
    "player_points",
    "player_rebounds",
    "player_assists",
    "player_threes",
    "player_points_assists",
    "player_points_rebounds_assists",
    "player_rebounds_assists",
    "player_turnovers",
]

MAPA_MERCADOS_ODDS_API = {
    "player_points": "PTS",
    "player_rebounds": "REB",
    "player_assists": "AST",
    "player_threes": "FG3M",
    "player_points_assists": "PA",
    "player_points_rebounds_assists": "PRA",
    "player_rebounds_assists": "RA",
    "player_turnovers": "TOV",
}

MAPA_STATS_PP = {
    "Points": "PTS",
    "Rebounds": "REB",
    "Assists": "AST",
    "3-PT Made": "FG3M",
    "Pts+Asts": "PA",
    "Pts+Rebs+Asts": "PRA",
    "Rebs+Asts": "RA",
    "Turnovers": "TOV",
}

ETIQUETAS_STATS = {
    "PTS": "Pts",
    "REB": "Reb",
    "AST": "Ast",
    "FG3M": "3P",
    "FGM": "TCA",
    "FGA": "TCI",
    "TOV": "Pérd",
    "STL": "Rob",
    "BLK": "Bloq",
    "SB": "Rob+Bloq",
    "PRA": "P+R+A",
    "PR": "Pts+Reb",
    "PA": "Pts+Ast",
    "RA": "Reb+Ast",
}

CUOTAS_RESPALDO_DEFAULT = [
    {"book": "Bet365", "over": "1.91", "under": "1.91"},
    {"book": "Betano", "over": "1.93", "under": "1.89"},
    {"book": "1xBet", "over": "1.95", "under": "1.87"},
]


def cargar_dotenv(ruta_env=".env"):
    archivo = Path(ruta_env)
    if not archivo.exists():
        return
    try:
        for linea in archivo.read_text(encoding="utf-8").splitlines():
            limpia = linea.strip()
            if not limpia or limpia.startswith("#") or "=" not in limpia:
                continue
            clave, valor = limpia.split("=", 1)
            clave = clave.strip()
            valor = valor.strip().strip('"').strip("'")
            if clave and clave not in os.environ:
                os.environ[clave] = valor
    except Exception as e:
        print(f"   -> Aviso al leer {ruta_env}: {e}")


def normalizar_nombre(nombre):
    if not nombre:
        return ""
    texto = unicodedata.normalize("NFD", str(nombre))
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    texto = texto.lower().replace(".", "").replace("-", " ").strip()
    for sufijo in (" jr", " sr", " ii", " iii", " iv"):
        if texto.endswith(sufijo):
            texto = texto[: -len(sufijo)].strip()
    return " ".join(texto.split())


def pedir_json_url(url, headers=None, timeout=15):
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8")), resp.headers


def _parsear_numero_header(headers_resp, clave):
    if not headers_resp:
        return None
    valor = headers_resp.get(clave)
    if valor is None:
        return None
    try:
        return float(str(valor).strip())
    except (TypeError, ValueError):
        return None


def registrar_uso_creditos(headers_resp, estado_creditos):
    last_cost = _parsear_numero_header(headers_resp, "x-requests-last")
    remaining = _parsear_numero_header(headers_resp, "x-requests-remaining")

    if last_cost is not None:
        estado_creditos["gastados_por_header"] += last_cost

    if remaining is not None:
        if estado_creditos["inicial"] is None:
            estado_creditos["inicial"] = remaining
        estado_creditos["ultimo_restante"] = remaining


def formatear_cuota_decimal(val):
    if val is None or val == "":
        return "1.91"
    try:
        num = float(val)
        if num > 0:
            return f"{num:.2f}"
    except (TypeError, ValueError):
        pass
    return str(val)


def obtener_datos_odds_api(estado_creditos):
    api_key = (os.environ.get("ODDS_API_KEY") or "").strip()
    resultado = {
        "lineas": {},
        "cuotas": {},
    }
    if not api_key:
        print("   -> Sin ODDS_API_KEY en .env ni en entorno. Se usará respaldo.")
        return resultado

    events_url = f"{ODDS_API_BASE}/sports/{ODDS_API_SPORT}/events?{urllib.parse.urlencode({'apiKey': api_key})}"

    try:
        eventos, headers_resp = pedir_json_url(events_url)
        registrar_uso_creditos(headers_resp, estado_creditos)
        restantes = estado_creditos["ultimo_restante"]
        if restantes is not None:
            print(f"   -> Créditos restantes al inicio: {restantes:g}")
    except Exception as e:
        print(f"   -> Aviso: error al consultar eventos en The Odds API ({e}).")
        return resultado

    if not isinstance(eventos, list) or not eventos:
        print("   -> The Odds API no devolvió eventos activos hoy.")
        return resultado

    print(f"   -> Eventos detectados en The Odds API: {len(eventos)}")
    mercados_str = ",".join(ODDS_API_MARKETS)

    for ev in eventos:
        event_id = ev.get("id")
        if not event_id:
            continue

        away_ev = ev.get("away_team", "Away")
        home_ev = ev.get("home_team", "Home")
        etiqueta_ev = f"{away_ev} @ {home_ev}"

        odds_url = (
            f"{ODDS_API_BASE}/sports/{ODDS_API_SPORT}/events/{event_id}/odds?"
            + urllib.parse.urlencode({
                "apiKey": api_key,
                "regions": ODDS_API_REGIONS,
                "markets": mercados_str,
                "oddsFormat": "decimal",
            })
        )

        try:
            detalle, h_odds = pedir_json_url(odds_url)
            registrar_uso_creditos(h_odds, estado_creditos)
            time.sleep(0.35)
        except Exception as e:
            print(f"   -> [Diagnóstico] {etiqueta_ev} ({event_id}): error al pedir /odds -> {e}")
            continue

        bookmakers = detalle.get("bookmakers", [])
        props_en_evento = 0
        mercados_vistos = set()

        for bookmaker in bookmakers:
            book_title = bookmaker.get("title") or bookmaker.get("key") or "Bookmaker"
            if str(bookmaker.get("key", "")).lower() == "stake":
                book_title = "Betano"

            for market in bookmaker.get("markets", []):
                m_key = market.get("key", "")
                stat_key = MAPA_MERCADOS_ODDS_API.get(m_key)
                if stat_key not in STATS_CON_LINEA_REAL:
                    continue

                mercados_vistos.add(stat_key)
                agrupados = {}

                for outcome in market.get("outcomes", []):
                    lado = str(outcome.get("name", "")).lower()
                    if lado not in ("over", "under"):
                        continue
                    jugador = outcome.get("description") or ""
                    punto = outcome.get("point")
                    precio = outcome.get("price")
                    nombre_norm = normalizar_nombre(jugador)
                    if not nombre_norm or punto is None:
                        continue

                    try:
                        punto_float = float(punto)
                    except (TypeError, ValueError):
                        continue

                    clave = (nombre_norm, stat_key)
                    if clave not in resultado["lineas"]:
                        resultado["lineas"][clave] = punto_float
                        props_en_evento += 1

                    entry = agrupados.setdefault(
                        (nombre_norm, punto_float),
                        {"book": book_title, "over": None, "under": None},
                    )
                    if lado == "over":
                        entry["over"] = formatear_cuota_decimal(precio)
                    elif lado == "under":
                        entry["under"] = formatear_cuota_decimal(precio)

                for (nombre_norm, punto_float), datos_cuota in agrupados.items():
                    if datos_cuota["over"] is None and datos_cuota["under"] is None:
                        continue
                    clave = (nombre_norm, stat_key)
                    lista_books = resultado["cuotas"].setdefault(clave, [])
                    if len(lista_books) < 4:
                        lista_books.append({
                            "book": datos_cuota["book"],
                            "point": punto_float,
                            "over": datos_cuota["over"] or "1.91",
                            "under": datos_cuota["under"] or "1.91",
                        })

        mercados_txt = ", ".join(sorted(mercados_vistos)) if mercados_vistos else "ninguno"
        print(
            f"   -> [Diagnóstico] {etiqueta_ev}: {len(bookmakers)} casas, "
            f"{props_en_evento} líneas cargadas, mercados: [{mercados_txt}]"
        )

    print(
        f"   -> Total líneas reales descargadas de The Odds API: {len(resultado['lineas'])} props "
        f"y {len(resultado['cuotas'])} bloques de cuotas decimales."
    )
    return resultado


def obtener_lineas_prizepicks():
    url = "https://api.prizepicks.com/projections?league_id=7&per_page=1000&single_stat=true"
    headers = {
        "Referer": "https://app.prizepicks.com/",
        "Origin": "https://app.prizepicks.com",
    }
    lineas_map = {}

    try:
        payload, _ = pedir_json_url(url, headers=headers)

        jugadores_id = {}
        for item in payload.get("included", []):
            if item.get("type") == "new_player":
                pid = item.get("id")
                pname = item.get("attributes", {}).get("name", "")
                if pid and pname:
                    jugadores_id[pid] = normalizar_nombre(pname)

        for proj in payload.get("data", []):
            attrs = proj.get("attributes", {})
            if attrs.get("odds_type") and attrs.get("odds_type") != "standard":
                continue

            stat_raw = attrs.get("stat_type", "")
            stat_key = MAPA_STATS_PP.get(stat_raw)
            if stat_key not in STATS_CON_LINEA_REAL:
                continue

            line_score = attrs.get("line_score")
            if line_score is None:
                continue

            rel_player = (
                proj.get("relationships", {})
                .get("new_player", {})
                .get("data", {})
                .get("id")
            )
            nombre_norm = jugadores_id.get(rel_player)
            if not nombre_norm:
                continue

            try:
                lineas_map[(nombre_norm, stat_key)] = float(line_score)
            except (TypeError, ValueError):
                continue

        print(f"   -> Líneas de respaldo (PrizePicks): {len(lineas_map)} props.")
    except Exception as e:
        print(f"   -> Aviso: no se pudieron descargar líneas de PrizePicks ({e}).")

    return lineas_map


def obtener_datos_reales_del_dia(estado_creditos):
    datos_odds = obtener_datos_odds_api(estado_creditos)
    if datos_odds["lineas"]:
        return datos_odds
    print("   -> Usando respaldo de PrizePicks...")
    return {
        "lineas": obtener_lineas_prizepicks(),
        "cuotas": {},
    }


def resumen_creditos_ejecucion(estado_creditos):
    inicial = estado_creditos.get("inicial")
    ultimo = estado_creditos.get("ultimo_restante")
    gastados_header = estado_creditos.get("gastados_por_header", 0.0)

    if inicial is not None and ultimo is not None:
        gastados_diff = max(0.0, inicial - ultimo)
        gastados = gastados_header if gastados_header > 0 else gastados_diff
        return f"Créditos gastados en esta ejecución: {gastados:g} (restantes: {ultimo:g})"

    if gastados_header > 0:
        return f"Créditos gastados en esta ejecución: {gastados_header:g}"

    return "Créditos gastados en esta ejecución: 0 (sin consultas cobradas a The Odds API)"


def obtener_equipos_dict():
    lista = teams.get_teams()
    return {t["id"]: t for t in lista}


def calcular_linea_base(valores):
    if not valores:
        return 0.5
    muestra = valores[:10]
    prom = sum(muestra) / len(muestra)
    if prom <= 0:
        return 0.5
    linea = round(prom * 2) / 2 if (round(prom * 2) % 2 == 1) else round(prom) - 0.5
    return max(0.5, float(linea))


def obtener_linea_final(lineas_map, nombre_jugador, stat_key, valores_recientes):
    if stat_key in STATS_CON_LINEA_REAL:
        clave = (normalizar_nombre(nombre_jugador), stat_key)
        if clave in lineas_map:
            return lineas_map[clave], True

    return calcular_linea_base(valores_recientes), False


def obtener_cuotas_finales(cuotas_map, nombre_jugador, stat_key):
    clave = (normalizar_nombre(nombre_jugador), stat_key)
    reales = cuotas_map.get(clave)
    if reales:
        return [
            {
                "book": item["book"],
                "over": formatear_cuota_decimal(item.get("over")),
                "under": formatear_cuota_decimal(item.get("under")),
            }
            for item in reales[:3]
        ]
    return [dict(item) for item in CUOTAS_RESPALDO_DEFAULT]


def parsear_minutos(val):
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val).strip()
    if ":" in txt:
        partes = txt.split(":")
        try:
            mins = float(partes[0])
            segs = float(partes[1]) / 60.0
            return mins + segs
        except ValueError:
            return 0.0
    try:
        return float(txt)
    except ValueError:
        return 0.0


def parsear_fecha_partido(fecha_raw):
    txt = str(fecha_raw or "").strip()
    if not txt:
        return None
    for fmt in ("%b %d, %Y", "%b %d %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(txt, fmt)
        except ValueError:
            continue
    return None


def jugador_disponible(nombre, ultimos_20, minutos_list, fecha_ref_dt):
    bajas_norm = {normalizar_nombre(x) for x in BAJAS_HOY}
    if normalizar_nombre(nombre) in bajas_norm:
        return False, "Marcado en BAJAS_HOY"

    if not ultimos_20 or not minutos_list:
        return False, "Sin registros recientes"

    ultimo_min = minutos_list[-1]
    if ultimo_min < MIN_MINUTOS_ULTIMO_JUEGO:
        return False, f"Solo {ultimo_min:.1f} min en su último juego"

    ultimos_3_min = minutos_list[-3:]
    prom_3 = sum(ultimos_3_min) / len(ultimos_3_min)
    if prom_3 < MIN_MINUTOS_ULTIMOS_3:
        return False, f"{prom_3:.1f} min prom en últimos 3 juegos"

    ultimo_partido_dt = parsear_fecha_partido(ultimos_20[-1].get("GAME_DATE"))
    if ultimo_partido_dt:
        dias_sin_jugar = (fecha_ref_dt.date() - ultimo_partido_dt.date()).days
        if dias_sin_jugar > MAX_DIAS_SIN_JUGAR:
            return False, f"Sin jugar hace {dias_sin_jugar} días"

    return True, "ok"


def registrar_baja(injuries_out, player_id, nombre, team_info, posicion, motivo):
    pid_str = str(player_id)
    for item in injuries_out:
        if item["id"] == pid_str:
            return
    injuries_out.append({
        "id": pid_str,
        "name": nombre,
        "team": team_info.get("abbreviation", "NBA"),
        "teamName": team_info.get("full_name", team_info.get("abbreviation", "NBA")),
        "pos": posicion or "NBA",
        "reason": motivo,
    })


def parsear_tabla(endpoint_obj, index=0):
    data = endpoint_obj.get_dict()
    result_set = data["resultSets"][index]
    headers = result_set["headers"]
    return [dict(zip(headers, row)) for row in result_set["rowSet"]]


def construir_bloque_stat(etiqueta, linea, valores, odds_list=None, def_rank=15):
    return {
        "label": etiqueta,
        "line": linea,
        "values": valores,
        "defRank": def_rank,
        "defAllowed": "Promedio NBA",
        "odds": odds_list if odds_list else [dict(item) for item in CUOTAS_RESPALDO_DEFAULT],
    }


def main():
    cargar_dotenv(".env")
    estado_creditos = {
        "inicial": None,
        "ultimo_restante": None,
        "gastados_por_header": 0.0,
    }

    print("0. Descargando líneas y cuotas reales NBA del día...")
    datos_reales = obtener_datos_reales_del_dia(estado_creditos)
    lineas_reales = datos_reales["lineas"]
    cuotas_reales = datos_reales["cuotas"]

    print("1. Buscando partidos NBA de hoy...")
    equipos_map = obtener_equipos_dict()
    hoy_dt = datetime.now()
    hoy_str = hoy_dt.strftime("%Y-%m-%d")

    sb_data = scoreboardv3.ScoreboardV3(game_date=hoy_str).get_dict()
    games_raw = sb_data.get("scoreboard", {}).get("games", [])

    if not games_raw:
        print("Hoy no hay partidos oficiales programados. Probando fecha de ejemplo...")
        sb_data = scoreboardv3.ScoreboardV3(game_date="2026-12-02").get_dict()
        games_raw = sb_data.get("scoreboard", {}).get("games", [])

    games_out = []
    players_out = []
    injuries_out = []
    total_lineas_reales_usadas = 0
    jugadores_sin_linea_real = []

    for g in games_raw:
        home_info = g.get("homeTeam", {})
        away_info = g.get("awayTeam", {})
        home_id = home_info.get("teamId")
        away_id = away_info.get("teamId")

        home_team = equipos_map.get(home_id, {
            "abbreviation": home_info.get("teamTricode", "LOC"),
            "full_name": f"{home_info.get('teamCity', '')} {home_info.get('teamName', 'Local')}".strip()
        })
        away_team = equipos_map.get(away_id, {
            "abbreviation": away_info.get("teamTricode", "VIS"),
            "full_name": f"{away_info.get('teamCity', '')} {away_info.get('teamName', 'Visitante')}".strip()
        })

        match_id = f"{away_team['abbreviation']}-{home_team['abbreviation']}"
        hora_txt = g.get("gameStatusText", "21:30 ET")

        games_out.append({
            "id": match_id,
            "away": away_team["abbreviation"],
            "awayName": away_team["full_name"],
            "home": home_team["abbreviation"],
            "homeName": home_team["full_name"],
            "time": hora_txt,
            "spread": "Línea Live",
            "total": "O/U Live"
        })

        for team_id, team_info, rival_info, es_local in [
            (away_id, away_team, home_team, False),
            (home_id, home_team, away_team, True)
        ]:
            if not team_id:
                continue
            print(f"2. Descargando plantel de {team_info['abbreviation']}...")
            try:
                roster_ep = commonteamroster.CommonTeamRoster(
                    team_id=team_id, season=TEMPORADA_ACTUAL
                )
                roster = parsear_tabla(roster_ep, 0)
            except Exception as e:
                print(f"   Error en plantel {team_info['abbreviation']}: {e}")
                continue

            for p in roster[:MAX_JUGADORES_POR_EQUIPO]:
                player_id = p["PLAYER_ID"]
                nombre = p["PLAYER"]
                posicion = p.get("POSITION", "G-F")
                print(f"   -> Cargando últimos 20 partidos de {nombre}...")

                try:
                    log_ep = playergamelog.PlayerGameLog(
                        player_id=player_id, season=TEMPORADA_ACTUAL
                    )
                    log = parsear_tabla(log_ep, 0)
                    time.sleep(0.6)
                except Exception as e:
                    print(f"      Saltando {nombre}: {e}")
                    continue

                if len(log) < 5:
                    continue

                ultimos_20 = list(reversed(log[:20]))

                minutos_list = [parsear_minutos(row.get("MIN")) for row in ultimos_20]
                prom_min = sum(minutos_list) / len(minutos_list) if minutos_list else 0.0

                if prom_min < MIN_MINUTOS_PROMEDIO:
                    print(f"      Saltando {nombre} ({prom_min:.1f} min prom < {MIN_MINUTOS_PROMEDIO})")
                    continue

                disponible, motivo = jugador_disponible(nombre, ultimos_20, minutos_list, hoy_dt)
                if not disponible:
                    print(f"      Baja registrada: {nombre} ({motivo})")
                    registrar_baja(injuries_out, player_id, nombre, team_info, posicion, motivo)
                    continue

                series = {
                    "PTS": [], "REB": [], "AST": [], "FG3M": [],
                    "FGM": [], "FGA": [],
                    "TOV": [], "STL": [], "BLK": [], "SB": [],
                    "PRA": [], "PR": [], "PA": [], "RA": []
                }
                dates_list, opps_list = [], []

                for row in ultimos_20:
                    pts = int(row.get("PTS", 0) or 0)
                    reb = int(row.get("REB", 0) or 0)
                    ast = int(row.get("AST", 0) or 0)
                    fg3 = int(row.get("FG3M", 0) or 0)
                    fgm = int(row.get("FGM", 0) or 0)
                    fga = int(row.get("FGA", 0) or 0)
                    tov = int(row.get("TOV", 0) or 0)
                    stl = int(row.get("STL", 0) or 0)
                    blk = int(row.get("BLK", 0) or 0)

                    series["PTS"].append(pts)
                    series["REB"].append(reb)
                    series["AST"].append(ast)
                    series["FG3M"].append(fg3)
                    series["FGM"].append(fgm)
                    series["FGA"].append(fga)
                    series["TOV"].append(tov)
                    series["STL"].append(stl)
                    series["BLK"].append(blk)
                    series["SB"].append(stl + blk)
                    series["PRA"].append(pts + reb + ast)
                    series["PR"].append(pts + reb)
                    series["PA"].append(pts + ast)
                    series["RA"].append(reb + ast)

                    dates_list.append(str(row.get("GAME_DATE", ""))[:6])
                    matchup = str(row.get("MATCHUP", ""))
                    rival_abrev = matchup.split(" ")[-1] if matchup else "RIV"
                    opps_list.append(rival_abrev)

                stats_obj = {}
                reales_en_jugador = 0
                for key, label in ETIQUETAS_STATS.items():
                    vals = series[key]
                    linea, es_real = obtener_linea_final(
                        lineas_reales, nombre, key, list(reversed(vals))
                    )
                    if es_real:
                        total_lineas_reales_usadas += 1
                        reales_en_jugador += 1
                    odds_jugador = obtener_cuotas_finales(cuotas_reales, nombre, key)
                    stats_obj[key] = construir_bloque_stat(label, linea, vals, odds_jugador)

                if reales_en_jugador == 0:
                    jugadores_sin_linea_real.append(f"{nombre} ({team_info['abbreviation']})")

                rival_label = f"{'vs' if es_local else '@'} {rival_info['abbreviation']}"

                players_out.append({
                    "id": str(player_id),
                    "name": nombre,
                    "team": team_info["abbreviation"],
                    "pos": posicion,
                    "gameId": match_id,
                    "opponent": rival_label,
                    "oppFull": rival_info["full_name"],
                    "dates": dates_list,
                    "opps": opps_list,
                    "stats": stats_obj,
                })

    salida = {
        "updatedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "games": games_out,
        "players": players_out,
        "injuries": injuries_out,
    }

    with open("nba_props_data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)

    print(
        f"\n¡Listo! Se guardaron {len(games_out)} partidos, {len(players_out)} jugadores, "
        f"{len(injuries_out)} bajas y {total_lineas_reales_usadas} líneas reales en nba_props_data.json"
    )
    if jugadores_sin_linea_real:
        muestra_sin = ", ".join(jugadores_sin_linea_real[:12])
        extra = f" (+{len(jugadores_sin_linea_real) - 12} más)" if len(jugadores_sin_linea_real) > 12 else ""
        print(f"   -> [Diagnóstico] Jugadores sin línea real (usaron base): {muestra_sin}{extra}")
    print(resumen_creditos_ejecucion(estado_creditos))


if __name__ == "__main__":
    main()
