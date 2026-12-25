import json
from datetime import datetime
from pathlib import Path

from nba_api.stats.endpoints import scoreboardv3, leaguegamelog
from nba_api.stats.static import teams

TEMPORADA_ACTUAL = "2026-27"
CANTIDAD_ULTIMOS_PARTIDOS = 10
ARCHIVO_SALIDA = "nba_team_stats.json"


def parsear_tabla(endpoint_obj, index=0):
    data = endpoint_obj.get_dict()
    result_set = data["resultSets"][index]
    headers = result_set["headers"]
    return [dict(zip(headers, row)) for row in result_set["rowSet"]]


def obtener_equipos_dict():
    return {equipo["id"]: equipo for equipo in teams.get_teams()}


def obtener_historial_equipos():
    print("Descargando historial de equipos de la temporada...")

    endpoint = leaguegamelog.LeagueGameLog(
        season=TEMPORADA_ACTUAL,
        season_type_all_star="Regular Season",
        player_or_team_abbreviation="T",
    )
    registros = parsear_tabla(endpoint, 0)

    # Agrupa las dos filas de cada partido para obtener puntos anotados
    # y puntos recibidos por cada equipo.
    partidos = {}
    for fila in registros:
        game_id = str(fila.get("GAME_ID", ""))
        team_id = str(fila.get("TEAM_ID", ""))
        if not game_id or not team_id:
            continue

        partidos.setdefault(game_id, {})[team_id] = {
            "date": str(fila.get("GAME_DATE") or ""),
            "points": float(fila.get("PTS") or 0),
        }

    historial = {}
    for equipos_partido in partidos.values():
        if len(equipos_partido) != 2:
            continue

        ids = list(equipos_partido.keys())
        for team_id, opponent_id in ((ids[0], ids[1]), (ids[1], ids[0])):
            propio = equipos_partido[team_id]
            rival = equipos_partido[opponent_id]
            historial.setdefault(team_id, []).append({
                "date": propio["date"],
                "points": propio["points"],
                "pointsAllowed": rival["points"],
            })

    estadisticas = {}
    for team_id, juegos in historial.items():
        # La fecha viene normalmente como YYYY-MM-DD; se ordena de más
        # reciente a más antiguo y se toman hasta 10 partidos.
        ultimos = sorted(
            juegos,
            key=lambda juego: juego["date"],
            reverse=True,
        )[:CANTIDAD_ULTIMOS_PARTIDOS]

        if not ultimos:
            continue

        cantidad = len(ultimos)
        estadisticas[team_id] = {
            "gamesPlayed": cantidad,
            "avgPoints": round(
                sum(j["points"] for j in ultimos) / cantidad, 1
            ),
            "avgPointsAllowed": round(
                sum(j["pointsAllowed"] for j in ultimos) / cantidad, 1
            ),
            "recentGames": ultimos,
        }

    print(f"Historial preparado para {len(estadisticas)} equipos.")
    return estadisticas


def obtener_partidos_hoy():
    fecha_hoy = datetime.now().strftime("%Y-%m-%d")
    endpoint = scoreboardv3.ScoreboardV3(game_date=fecha_hoy)
    data = endpoint.get_dict()
    return fecha_hoy, data.get("scoreboard", {}).get("games", [])


def main():
    equipos_map = obtener_equipos_dict()
    fecha_hoy, partidos_raw = obtener_partidos_hoy()

    if not partidos_raw:
        print(f"No se encontraron partidos para {fecha_hoy}.")
        partidos = []
    else:
        historial = obtener_historial_equipos()
        partidos = []

        for partido in partidos_raw:
            local = partido.get("homeTeam", {})
            visitante = partido.get("awayTeam", {})
            local_id = str(local.get("teamId", ""))
            visitante_id = str(visitante.get("teamId", ""))

            local_info = equipos_map.get(int(local_id)) if local_id.isdigit() else None
            visitante_info = equipos_map.get(int(visitante_id)) if visitante_id.isdigit() else None

            local_abrev = (
                local_info["abbreviation"] if local_info
                else local.get("teamTricode", "LOC")
            )
            visitante_abrev = (
                visitante_info["abbreviation"] if visitante_info
                else visitante.get("teamTricode", "VIS")
            )

            partidos.append({
                "id": f"{visitante_abrev}-{local_abrev}",
                "away": visitante_abrev,
                "awayName": (
                    visitante_info["full_name"] if visitante_info
                    else f'{visitante.get("teamCity", "")} {visitante.get("teamName", "Visitante")}'.strip()
                ),
                "home": local_abrev,
                "homeName": (
                    local_info["full_name"] if local_info
                    else f'{local.get("teamCity", "")} {local.get("teamName", "Local")}'.strip()
                ),
                "time": partido.get("gameStatusText", ""),
                "teamStats": {
                    "home": historial.get(local_id, {}),
                    "away": historial.get(visitante_id, {}),
                },
            })

    salida = {
        "updatedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "date": fecha_hoy,
        "games": partidos,
        "note": (
            "Promedios informativos calculados con los últimos 10 partidos "
            "disponibles de cada equipo en la temporada."
        ),
    }

    Path(ARCHIVO_SALIDA).write_text(
        json.dumps(salida, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Archivo generado: {ARCHIVO_SALIDA}")
    print(f"Partidos guardados: {len(partidos)}")


if __name__ == "__main__":
    main()
