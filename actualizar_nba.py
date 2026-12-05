import json
import time
import unicodedata
import urllib.request
from datetime import datetime
from nba_api.stats.endpoints import scoreboardv3, playergamelog, commonteamroster
from nba_api.stats.static import teams

TEMPORADA_ACTUAL = "2026-27"
MAX_JUGADORES_POR_EQUIPO = 12
MIN_MINUTOS_PROMEDIO = 15.0  # Cambiá a 10.0 si querés incluir más rotación

MAPA_STATS_PP = {
    "Points": "PTS",
    "Rebounds": "REB",
    "Assists": "AST",
    "3-PT Made": "FG3M",
    "Pts+Rebs+Asts": "PRA",
}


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


def obtener_lineas_prizepicks():
    """
    Descarga las líneas NBA activas del día desde el feed público de PrizePicks
    (sin API key ni costo) y devuelve un dict: {(nombre_normalizado, stat_key): linea_float}
    """
    url = "https://api.prizepicks.com/projections?league_id=7&per_page=1000&single_stat=true"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://app.prizepicks.com/",
        "Origin": "https://app.prizepicks.com",
    }
    lineas_map = {}

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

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
            if not stat_key:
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

        print(f"   -> Líneas reales descargadas: {len(lineas_map)} props activos de NBA.")
    except Exception as e:
        print(f"   -> Aviso: no se pudieron descargar líneas externas ({e}). Se usará cálculo base.")

    return lineas_map


def obtener_equipos_dict():
    lista = teams.get_teams()
    return {t["id"]: t for t in lista}


def calcular_linea_base(valores):
    if not valores:
        return 10.5
    prom = sum(valores[:10]) / min(len(valores), 10)
    return round(prom * 2) / 2 if (round(prom * 2) % 2 == 1) else round(prom) - 0.5


def obtener_linea_final(lineas_map, nombre_jugador, stat_key, valores_recientes):
    clave = (normalizar_nombre(nombre_jugador), stat_key)
    if clave in lineas_map:
        return lineas_map[clave], True
    return calcular_linea_base(valores_recientes), False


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


def parsear_tabla(endpoint_obj, index=0):
    data = endpoint_obj.get_dict()
    result_set = data["resultSets"][index]
    headers = result_set["headers"]
    return [dict(zip(headers, row)) for row in result_set["rowSet"]]


def main():
    print("0. Descargando líneas reales NBA del día...")
    lineas_reales = obtener_lineas_prizepicks()

    print("1. Buscando partidos NBA de hoy...")
    equipos_map = obtener_equipos_dict()
    hoy_str = datetime.now().strftime("%Y-%m-%d")

    sb_data = scoreboardv3.ScoreboardV3(game_date=hoy_str).get_dict()
    games_raw = sb_data.get("scoreboard", {}).get("games", [])

    if not games_raw:
        print("Hoy no hay partidos oficiales programados. Probando fecha de ejemplo...")
        sb_data = scoreboardv3.ScoreboardV3(game_date="2026-12-02").get_dict()
        games_raw = sb_data.get("scoreboard", {}).get("games", [])

    games_out = []
    players_out = []
    total_lineas_reales_usadas = 0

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

                pts_list, reb_list, ast_list, fg3_list, pra_list = [], [], [], [], []
                dates_list, opps_list = [], []

                for row in ultimos_20:
                    pts = int(row.get("PTS", 0) or 0)
                    reb = int(row.get("REB", 0) or 0)
                    ast = int(row.get("AST", 0) or 0)
                    fg3 = int(row.get("FG3M", 0) or 0)

                    pts_list.append(pts)
                    reb_list.append(reb)
                    ast_list.append(ast)
                    fg3_list.append(fg3)
                    pra_list.append(pts + reb + ast)

                    dates_list.append(str(row.get("GAME_DATE", ""))[:6])
                    matchup = str(row.get("MATCHUP", ""))
                    rival_abrev = matchup.split(" ")[-1] if matchup else "RIV"
                    opps_list.append(rival_abrev)

                linea_pts, real_pts = obtener_linea_final(lineas_reales, nombre, "PTS", list(reversed(pts_list)))
                linea_reb, real_reb = obtener_linea_final(lineas_reales, nombre, "REB", list(reversed(reb_list)))
                linea_ast, real_ast = obtener_linea_final(lineas_reales, nombre, "AST", list(reversed(ast_list)))
                linea_fg3, real_fg3 = obtener_linea_final(lineas_reales, nombre, "FG3M", list(reversed(fg3_list)))
                linea_pra, real_pra = obtener_linea_final(lineas_reales, nombre, "PRA", list(reversed(pra_list)))

                total_lineas_reales_usadas += sum([real_pts, real_reb, real_ast, real_fg3, real_pra])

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
                    "stats": {
                        "PTS": {
                            "label": "Puntos",
                            "line": linea_pts,
                            "values": pts_list,
                            "defRank": 15,
                            "defAllowed": "Promedio NBA",
                            "odds": [
                                {"book": "Bet365", "over": "-110", "under": "-110"},
                                {"book": "Stake", "over": "-108", "under": "-112"},
                                {"book": "1xBet", "over": "-105", "under": "-115"}
                            ]
                        },
                        "REB": {
                            "label": "Rebotes",
                            "line": linea_reb,
                            "values": reb_list,
                            "defRank": 14,
                            "defAllowed": "Promedio NBA",
                            "odds": [
                                {"book": "Bet365", "over": "-115", "under": "-105"},
                                {"book": "Stake", "over": "-112", "under": "-108"},
                                {"book": "1xBet", "over": "-110", "under": "-110"}
                            ]
                        },
                        "AST": {
                            "label": "Asistencias",
                            "line": linea_ast,
                            "values": ast_list,
                            "defRank": 16,
                            "defAllowed": "Promedio NBA",
                            "odds": [
                                {"book": "Bet365", "over": "-110", "under": "-110"},
                                {"book": "Stake", "over": "-114", "under": "-106"},
                                {"book": "1xBet", "over": "-108", "under": "-112"}
                            ]
                        },
                        "FG3M": {
                            "label": "Triples",
                            "line": linea_fg3,
                            "values": fg3_list,
                            "defRank": 12,
                            "defAllowed": "Promedio NBA",
                            "odds": [
                                {"book": "Bet365", "over": "+105", "under": "-125"},
                                {"book": "Stake", "over": "+100", "under": "-120"},
                                {"book": "1xBet", "over": "+102", "under": "-122"}
                            ]
                        },
                        "PRA": {
                            "label": "Pts + Reb + Ast",
                            "line": linea_pra,
                            "values": pra_list,
                            "defRank": 15,
                            "defAllowed": "Promedio NBA",
                            "odds": [
                                {"book": "Bet365", "over": "-110", "under": "-110"},
                                {"book": "Stake", "over": "-110", "under": "-110"},
                                {"book": "1xBet", "over": "-107", "under": "-113"}
                            ]
                        }
                    }
                })

    salida = {
        "updatedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "games": games_out,
        "players": players_out
    }

    with open("nba_props_data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)

    print(
        f"\n¡Listo! Se guardaron {len(games_out)} partidos, {len(players_out)} jugadores "
        f"y {total_lineas_reales_usadas} líneas reales en nba_props_data.json"
    )


if __name__ == "__main__":
    main()
