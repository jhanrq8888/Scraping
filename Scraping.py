import os
import time
import requests
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.keys import Keys
import undetected_chromedriver as uc

# ==========================================
# CONFIGURACIÓN GENERAL
# ==========================================
DEPARTAMENTO = "ICA"

ROOT_DIR = os.path.abspath("DATOS_SENAMHI")
BASE_DIR = os.path.join(ROOT_DIR, DEPARTAMENTO)
CHROME_PROFILE = os.path.abspath("chrome_profile")

os.makedirs(BASE_DIR, exist_ok=True)


def iniciar_driver():
    options = uc.ChromeOptions()
    options.add_argument(f'--user-data-dir={CHROME_PROFILE}')
    options.add_experimental_option("prefs", {"safebrowsing.enabled": True})

    driver = uc.Chrome(options=options, version_main=146)
    driver.maximize_window()
    return driver


# ========================================================================
# EL PARSER EXACTO
# ========================================================================
def limpiar_html_nativamente(driver, html_text):
    script = """
        var html = arguments[0];
        var parser = new DOMParser();
        var doc = parser.parseFromString(html, "text/html");

        var csv = [];
        var container = doc.getElementById("container");
        var tableHidden = doc.getElementById("tableHidden");
        var tableData = doc.getElementById("dataTable");

        if (container) {
            var lados = container.querySelectorAll('div');
            if (lados.length >= 2) {
                var izq = lados[0].innerText.trim().replace(/\\s+/g, ' ');
                var der = lados[1].innerText.trim().replace(/\\s+/g, ' ');
                csv.push(izq + "," + der);
            }
        }
        if (tableHidden) {
            var rows = tableHidden.querySelectorAll('tr');
            for (var i = 0; i < rows.length; i++) {
                var cols = rows[i].querySelectorAll('td,th');
                var rowData = Array.from(cols).map(td => td.innerText.trim().replace(/\\s+/g, ' '));
                if (rowData.length > 0 && rowData.join('').trim() !== '') csv.push(rowData.join(','));
            }
        }
        if (tableData) {
            var rows = tableData.querySelectorAll('tr');
            for (var i = 0; i < rows.length; i++) {
                var cols = rows[i].querySelectorAll('td,th');
                var rowData = Array.from(cols).map(td => td.innerText.trim().replace(/\\s+/g, ' '));
                if (rowData.length > 0 && rowData.join('').trim() !== '') csv.push(rowData.join(','));
            }
        }
        return csv.join('\\n');
    """
    return driver.execute_script(script, html_text)


def extraer_datos():
    driver = None
    url = f"https://www.senamhi.gob.pe/main.php?dp={DEPARTAMENTO.lower()}&p=estaciones"

    try:
        print(f"------------------Iniciando---------------- - {DEPARTAMENTO}...")
        driver = iniciar_driver()
        driver.get(url)
        wait = WebDriverWait(driver, 20)
        time.sleep(5)

        iframe_mapa = wait.until(EC.presence_of_element_located((By.XPATH, "//iframe[contains(@src, 'mapas')]")))
        driver.switch_to.frame(iframe_mapa)

        marcadores = wait.until(EC.presence_of_all_elements_located((By.CLASS_NAME, "leaflet-marker-icon")))
        print(f" Se detectaron {len(marcadores)} estaciones.")

        if len(marcadores) == 0: return

        # BUCLE PRINCIPAL
        for i in range(len(marcadores)):
            try:
                puntos = wait.until(EC.presence_of_all_elements_located((By.CLASS_NAME, "leaflet-marker-icon")))
                nombre_marker = puntos[i].get_attribute("title") or f"Estacion_{i}"

                print(f"\n| [{i + 1}/{len(marcadores)}] Estación: {nombre_marker}")
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", puntos[i])
                time.sleep(1)
                driver.execute_script("arguments[0].click();", puntos[i])

                iframe_detalle = wait.until(EC.presence_of_element_located((By.CLASS_NAME, "iframeLoad")))
                driver.switch_to.frame(iframe_detalle)

                time.sleep(5)
                captcha_divs = driver.find_elements(By.ID, "captcha-section")
                if captcha_divs and captcha_divs[0].is_displayed():
                    print("CLOUDFLARE ACTIVO! Resuélvelo en Chrome...")
                    WebDriverWait(driver, 300).until(EC.invisibility_of_element_located((By.ID, "captcha-section")))
                    time.sleep(2)

                btn_tabla = wait.until(EC.presence_of_element_located((By.ID, "tabla-tab")))
                driver.execute_script("arguments[0].click();", btn_tabla)
                time.sleep(2)

                datos_form = driver.execute_script("""
                    var p = {};
                    var m = [];
                    var actionUrl = window.location.href;

                    var sel = document.getElementById('CBOFiltro');
                    if(sel) {
                        for(var i=0; i<sel.options.length; i++) {
                            if(sel.options[i].value) m.push(sel.options[i].value);
                        }
                        var f = sel.closest('form');
                        if (f) {
                            actionUrl = f.action;
                            var fd = new FormData(f);
                            fd.forEach(function(value, key) { p[key] = value; });
                        } else {
                            ['estaciones', 't_e', 'estado', 'cod_old', 'cate_esta', 'alt'].forEach(function(id) {
                                var e = document.getElementById(id);
                                if(e) p[id] = e.value;
                            });
                        }
                    }
                    return { payload: p, meses: m, action: actionUrl };
                """)

                if not datos_form['meses']:
                    driver.switch_to.parent_frame()
                    driver.execute_script("document.querySelector('.leaflet-popup-close-button').click();")
                    continue

                folder_est = os.path.join(BASE_DIR, nombre_marker.strip().replace(" ", "_").replace("/", "-"))
                os.makedirs(folder_est, exist_ok=True)

                session = requests.Session()
                for cookie in driver.get_cookies():
                    session.cookies.set(cookie['name'], cookie['value'])

                headers = {
                    "User-Agent": driver.execute_script("return navigator.userAgent;"),
                    "Referer": driver.current_url,
                    "Origin": "https://www.senamhi.gob.pe",
                    "Content-Type": "application/x-www-form-urlencoded"
                }
                session.headers.update(headers)

                endpoint_url = datos_form['action']
                payload_base = datos_form['payload']

                driver.switch_to.default_content()

                # =================================================================
                # BUCLE A MÁXIMA VELOCIDAD CON REINTENTO INTELIGENTE DEL TOKEN
                # =================================================================
                for idx, fecha in enumerate(datos_form['meses']):
                    archivo_final = os.path.join(folder_est, f"{fecha}.csv")
                    if os.path.exists(archivo_final):
                        continue

                    print(f"Consultando {fecha}...", end="\r")

                    payload = payload_base.copy()
                    payload['CBOFiltro'] = fecha
                    payload['export2'] = 'exportar'

                    anio_consulta = ""
                    mes_consulta = ""
                    if '-' in fecha:
                        partes = fecha.split('-')
                        if len(partes) >= 2:
                            anio_consulta, mes_consulta = partes[0], partes[1]
                    elif len(fecha) == 6 and fecha.isdigit():
                        anio_consulta = fecha[:4]
                        mes_consulta = fecha[4:]

                    if anio_consulta and mes_consulta:
                        for clave in list(payload.keys()):
                            clave_str = str(clave).lower()
                            if clave_str in ['anio', 'año', 'anyo', 'year', 'hdd_anio']:
                                payload[clave] = anio_consulta
                            elif clave_str in ['mes', 'month', 'hdd_mes']:
                                payload[clave] = mes_consulta

                    max_reintentos = 4
                    for intento in range(max_reintentos):
                        try:
                            # Limpieza del token a partir del intento 1
                            if intento > 0 and 'cf-turnstile-response' in payload_base:
                                del payload_base['cf-turnstile-response']

                            if 'cf-turnstile-response' not in payload_base and 'cf-turnstile-response' in payload:
                                del payload['cf-turnstile-response']

                            # PARCHE: Último intento desesperado. Refrescamos la sesión por si el servidor nos bloqueó.
                            if intento == max_reintentos - 1:
                                session = requests.Session()
                                for cookie in driver.get_cookies():
                                    session.cookies.set(cookie['name'], cookie['value'])
                                session.headers.update(headers)

                            res = session.post(endpoint_url, data=payload, timeout=30)
                            csv_texto = limpiar_html_nativamente(driver, res.text)

                            if len(csv_texto.splitlines()) > 3:
                                with open(archivo_final, "w", encoding="utf-8-sig", newline="") as f:
                                    f.write(csv_texto)
                                print(f"[OK] {fecha} Guardado con éxito.          ")
                                break
                            else:
                                if intento < max_reintentos - 1:
                                    time.sleep(1.5)
                                else:
                                    print(f"[ERROR] {fecha} Tabla vacía en el servidor.  ")

                        except requests.exceptions.RequestException:
                            if intento < max_reintentos - 1:
                                time.sleep(2)
                            else:
                                print(f"{fecha} Error de red.                ")
                        except Exception:
                            break

                    time.sleep(0.1)  # Pausa cortísima entre meses exitosos
                # =================================================================

                # Cerrar estación
                iframe_mapa = driver.find_element(By.XPATH, "//iframe[contains(@src, 'mapas')]")
                driver.switch_to.frame(iframe_mapa)
                iframe_detalle = driver.find_element(By.CLASS_NAME, "iframeLoad")
                driver.switch_to.frame(iframe_detalle)
                driver.switch_to.parent_frame()
                try:
                    btn_close = wait.until(
                        EC.presence_of_element_located((By.CLASS_NAME, "leaflet-popup-close-button")))
                    driver.execute_script("arguments[0].click();", btn_close)
                except:
                    driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
                time.sleep(1)

            except Exception as e_est:
                print(f"Falló la estación. Recargando Selenium...")
                driver.switch_to.default_content()
                driver.get(url)
                time.sleep(6)
                driver.switch_to.frame(
                    wait.until(EC.presence_of_element_located((By.XPATH, "//iframe[contains(@src, 'mapas')]"))))
                continue

    finally:
        if driver:
            print(f"\nEXTRACCIÓN COMPLETA. Revisa la carpeta: {BASE_DIR}")
            try:
                driver.quit()
            except:
                pass


if __name__ == "__main__":
    extraer_datos()