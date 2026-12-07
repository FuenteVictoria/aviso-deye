# Aviso de consumo Deye para GitHub Actions.
# Lee el consumo en Deye Cloud y avisa por ntfy si llega al límite.
# Todos los datos privados llegan como "secretos" de GitHub (variables de entorno).
# No imprime consumos ni datos personales, porque los registros de un repositorio público son visibles.
import json, os, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timezone

BASE      = os.environ.get("DEYE_BASE", "https://eu1-developer.deyecloud.com").rstrip("/")
UMBRAL    = int(os.environ.get("UMBRAL_W", "5000"))
HISTERESIS = int(os.environ.get("HISTERESIS_W", "500"))
REPETIR_MIN = int(os.environ.get("REPETIR_MINUTOS", "30"))
NTFY      = os.environ.get("NTFY_SERVIDOR", "https://ntfy.sh")
ESTADO    = "estado.json"


def secreto(nombre):
    v = os.environ.get(nombre, "").strip()
    if not v:
        sys.exit(f"Falta el secreto {nombre} en GitHub.")
    return v


def post(url, cuerpo, token=None):
    datos = json.dumps(cuerpo).encode("utf-8")
    cab = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        cab["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=datos, headers=cab, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def deye(ruta, cuerpo, token=None):
    r = post(BASE + ruta, cuerpo, token)
    if "success" in r and not r["success"]:
        raise RuntimeError(f"Deye respondió error en {ruta.split('?')[0]}: código {r.get('code')} - {r.get('msg')}")
    return r


def aviso(titulo, mensaje, prioridad=4, etiquetas=("zap",)):
    if os.environ.get("SIN_ENVIAR") == "true":
        print("(no enviado)", titulo, "-", mensaje)
        return
    post(NTFY, {"topic": secreto("NTFY_TOPIC"), "title": titulo, "message": mensaje,
                "priority": prioridad, "tags": list(etiquetas)})
    print("Aviso enviado:", titulo.split(":")[0])


def hora_local():
    # Hora de España peninsular (aprox.: UTC+1 en invierno, UTC+2 en verano)
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Madrid")).strftime("%H:%M")
    except Exception:
        return datetime.now(timezone.utc).strftime("%H:%M UTC")


def cargar_estado():
    try:
        with open(ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"avisado": False, "ultimoAviso": 0, "erroresSeguidos": 0, "avisoErrorEnviado": False}


def guardar_estado(e):
    with open(ESTADO, "w", encoding="utf-8") as f:
        json.dump(e, f)


def leer_consumo():
    cuenta = secreto("DEYE_EMAIL")
    cuerpo = {"appSecret": secreto("DEYE_APP_SECRET"), "password": secreto("DEYE_PASSWORD_SHA256").lower()}
    cuerpo["email" if "@" in cuenta else "username"] = cuenta
    t = deye("/v1.0/account/token?appId=" + urllib.parse.quote(secreto("DEYE_APP_ID")), cuerpo)
    token = t.get("accessToken")
    if not token:
        raise RuntimeError("Deye no devolvió token.")
    d = deye("/v1.0/station/latest", {"stationId": int(secreto("DEYE_STATION_ID"))}, token)
    if d.get("consumptionPower") is None:
        raise RuntimeError("La respuesta de Deye no trae consumptionPower.")
    extra = ""
    if d.get("generationPower") is not None:
        extra += f" | Solar: {round(float(d['generationPower']))} W"
    if d.get("batterySOC") is not None:
        extra += f" | Batería: {d['batterySOC']} %"
    return round(float(d["consumptionPower"])), extra, token


def leer_red(token):
    """Devuelve True si llega la red al inversor, False si no, None si el dato es viejo (>20 min)."""
    r = deye("/v1.0/station/device", {"page": 1, "size": 50, "stationIds": [int(secreto("DEYE_STATION_ID"))]}, token)
    sn = next((x.get("deviceSn") for x in r.get("deviceListItems") or [] if x.get("deviceType") == "INVERTER"), None)
    if not sn:
        raise RuntimeError("No encuentro el inversor en la planta.")
    l = deye("/v1.0/device/latest", {"deviceList": [sn]}, token)
    dev = (l.get("deviceDataList") or [{}])[0]
    val = {x.get("key"): x.get("value") for x in dev.get("dataList") or []}
    if val.get("GridVoltageL1L2") is None or val.get("GridFrequency") is None:
        raise RuntimeError("El inversor no da el voltaje o la frecuencia de red.")
    if time.time() - float(dev.get("collectionTime") or 0) > 20 * 60:
        return None
    return float(val["GridVoltageL1L2"]) >= 150 and float(val["GridFrequency"]) >= 40


def main():
    if os.environ.get("PRUEBA") == "true":
        consumo, extra, _ = leer_consumo()   # comprueba también la conexión con Deye
        print("Lectura correcta.")
        aviso("Prueba de aviso Deye (GitHub)",
              f"GitHub lee bien tu planta: consumo {consumo} W a las {hora_local()}.{extra} Límite: {UMBRAL} W.",
              3, ("white_check_mark",))
        return

    simulado = os.environ.get("SIMULAR")
    e = cargar_estado()
    try:
        token = None
        if simulado:
            consumo, extra = int(simulado), ""
        else:
            consumo, extra, token = leer_consumo()
    except Exception as ex:
        e["erroresSeguidos"] = e.get("erroresSeguidos", 0) + 1
        print(f"ERROR leyendo Deye ({e['erroresSeguidos']} seguidos): {ex}")
        # Tras unos 6 fallos seguidos (~30-60 min), avisa una sola vez
        if e["erroresSeguidos"] >= 6 and not e.get("avisoErrorEnviado"):
            try:
                aviso("Aviso Deye sin datos", "GitHub no consigue leer Deye Cloud desde hace un rato.", 3, ("warning",))
                e["avisoErrorEnviado"] = True
            except Exception:
                pass
        guardar_estado(e)
        sys.exit(1)

    e["erroresSeguidos"] = 0
    e["avisoErrorEnviado"] = False
    print("Lectura correcta.")   # sin cifras: el registro es público

    ahora = time.time()
    if consumo >= UMBRAL:
        repetir = not e.get("avisado") or (ahora - e.get("ultimoAviso", 0)) / 60 >= REPETIR_MIN
        if repetir:
            titulo = f"Consumo sigue alto: {consumo} W" if e.get("avisado") else f"Consumo alto: {consumo} W"
            aviso(titulo, f"El consumo ha llegado a {consumo} W (límite {UMBRAL} W) a las {hora_local()}.{extra}", 5, ("zap", "warning"))
            e["avisado"] = True
            e["ultimoAviso"] = ahora
    elif e.get("avisado") and consumo < UMBRAL - HISTERESIS:
        aviso(f"Consumo normal: {consumo} W", f"El consumo ha bajado a {consumo} W a las {hora_local()}.", 3, ("white_check_mark",))
        e["avisado"] = False
        e["ultimoAviso"] = 0

    # Aviso de red eléctrica: cuando se va (casa solo con placas y baterías) y cuando vuelve
    try:
        simred = os.environ.get("SIMULAR_RED")
        hay_red = (simred == "1") if simred in ("0", "1") else (leer_red(token) if token else None)
        if hay_red is not None:
            antes = e.get("redPresente")
            if not hay_red and antes is not False:
                aviso("Sin red eléctrica",
                      f"No llega la red al inversor (comprobado a las {hora_local()}). La casa va solo con placas y "
                      f"baterías: no enciendas muchos aparatos a la vez (máx. 8000 W). Consumo: {consumo} W.{extra}",
                      5, ("rotating_light", "electric_plug"))
            elif hay_red and antes is False:
                aviso("Ha vuelto la red eléctrica", f"La red vuelve a llegar al inversor a las {hora_local()}.{extra}",
                      3, ("white_check_mark", "electric_plug"))
            e["redPresente"] = hay_red
    except Exception as ex:
        print(f"ERROR leyendo el estado de la red: {ex}")

    guardar_estado(e)


if __name__ == "__main__":
    main()
