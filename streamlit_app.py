import re
import os
import subprocess
from datetime import datetime, timedelta
import streamlit as st
import fitz  # PyMuPDF
from rapidocr_onnxruntime import RapidOCR
from playwright.sync_api import sync_playwright

st.set_page_config(page_title="Pedidos MediaMarkt -> SEPET", page_icon="📦", layout="centered")

@st.cache_resource
def init_ocr_and_browser():
    # Asegurar que Chromium de Playwright está instalado en el servidor gratuito
    subprocess.run(["playwright", "install", "chromium"], check=False)
    return RapidOCR()

ocr_engine = init_ocr_and_browser()

def extraer_datos_pdf(pdf_bytes: bytes) -> dict:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    texto_completo = ""

    for page in doc:
        texto = page.get_text("text")
        if texto and len(texto.strip()) > 50:
            texto_completo += texto + "\n"
        else:
            pix = page.get_pixmap(dpi=200)
            img_bytes = pix.tobytes("png")
            result, _ = ocr_engine(img_bytes)
            if result:
                lineas_ocr = [item[1] for item in result]
                texto_completo += "\n".join(lineas_ocr) + "\n"
    doc.close()

    match_online = re.search(r"Online[:\s.]*([0-9]{7,12})", texto_completo, re.IGNORECASE)
    if not match_online:
        match_alt = re.search(r"\b(50[0-9]{7})\b", texto_completo)
        n_online = match_alt.group(1) if match_alt else ""
    else:
        n_online = match_online.group(1)

    articulos = []
    patron_fila = re.compile(r"^\s*\d+\s+(\d+)\s+\d+\s+(\d{6,8})\s+([^\n]+)", re.MULTILINE)
    for m in patron_fila.finditer(texto_completo):
        unidades = int(m.group(1))
        codigo = m.group(2).strip()
        desc = m.group(3).strip()
        if codigo != "1152070" and "ENTREGA ONLINE" not in desc.upper():
            articulos.append({"codigo": codigo, "unidades": unidades})

    if not articulos:
        posibles_codigos = re.findall(r"\b(\d{7})\b", texto_completo)
        for cod in posibles_codigos:
            if cod != "1152070" and not cod.startswith("900") and not cod.startswith("640") and not cod.startswith("350"):
                if not any(a["codigo"] == cod for a in articulos):
                    articulos.append({"codigo": cod, "unidades": 1})

    manana = (datetime.now() + timedelta(days=1)).strftime("%d-%m-%Y")

    return {
        "n_online": n_online,
        "articulos": articulos,
        "fecha_entrega": manana
    }

def rellenar_campo(page, textos_etiqueta: list, valor: str):
    for label_txt in textos_etiqueta:
        xpath = (
            f'//label[contains(normalize-space(.), "{label_txt}")]/following::input[1] | '
            f'//label[contains(normalize-space(.), "{label_txt}")]/following::textarea[1]'
        )
        loc = page.locator(f"xpath={xpath}")
        if loc.count() > 0:
            elem = loc.first
            elem.evaluate("el => { el.removeAttribute('readonly'); el.removeAttribute('disabled'); }")
            elem.fill(valor)
            return True
    return False

def crear_pedido_sepet_sync(usuario, password, codigo_art, unidades_art, n_online, fecha_entrega, solicitante, notas, auto_enviar):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = browser.new_context(viewport={"width": 1280, "height": 1100})
        page = context.new_page()

        try:
            page.goto("https://online.sepet.es/gestion/89/pedidos", timeout=60000)
            page.wait_for_load_state("domcontentloaded")

            if page.locator('input[type="password"]').count() > 0:
                page.locator('input[type="text"], input[type="email"], input[name*="user" i], input[name*="login" i]').first.fill(usuario)
                page.locator('input[type="password"]').first.fill(password)
                page.locator('button[type="submit"], input[type="submit"], button:has-text("Entrar"), button:has-text("Iniciar")').first.click()
                page.wait_for_load_state("networkidle")

            if "gestion/89/pedidos" not in page.url:
                page.goto("https://online.sepet.es/gestion/89/pedidos")
                page.wait_for_load_state("networkidle")

            page.locator('a:has-text("Nuevo pedido"), button:has-text("Nuevo pedido")').first.click()
            page.wait_for_load_state("networkidle")

            btn_vaciar = page.locator('button:has-text("Vaciar"), a:has-text("Vaciar")')
            if btn_vaciar.count() > 0 and btn_vaciar.first.is_visible():
                if "No hay artículos en la entrada" not in page.content():
                    btn_vaciar.first.click()
                    page.wait_for_load_state("networkidle")

            # Añadir artículo(s) separados por coma si hay varios
            for cod in [c.strip() for c in codigo_art.split(",") if c.strip()]:
                page.locator('input[placeholder*="codigo" i], input[name*="codigo" i]').first.fill(cod)
                page.locator('//label[contains(., "Unidades")]/following::input[1]').first.fill(str(unidades_art))
                page.locator('button:has-text("Añadir"), input[value*="Añadir" i]').first.click()
                page.wait_for_load_state("networkidle")

            page.locator('a.btn-primary:has-text("Pedido"), button.btn-primary:has-text("Pedido"), a:text-is("Pedido"), button:text-is("Pedido")').last.click()
            page.wait_for_load_state("networkidle")

            link_manual = page.locator('a:has-text("Rellenar dirección manualmente"), button:has-text("Rellenar dirección manualmente")')
            if link_manual.count() > 0 and link_manual.first.is_visible():
                link_manual.first.click()
                page.wait_for_timeout(400)

            rellenar_campo(page, ["Dirección:", "Direccion:"], "Av. de Ayyo")
            rellenar_campo(page, ["Localidad:"], "Adeje")
            rellenar_campo(page, ["Codigo Postal:", "Código Postal:"], "38670")

            select_prov = page.locator('//label[contains(., "Provincia")]/following::select[1]')
            if select_prov.count() > 0:
                select_prov.first.evaluate("el => { el.removeAttribute('disabled'); el.removeAttribute('readonly'); }")
                try:
                    select_prov.first.select_option(label="Santa Cruz de Tenerife")
                except Exception:
                    pass

            rellenar_campo(page, ["* Nombre:", "Nombre:"], f"PEDIDO ONLINE {n_online}")
            rellenar_campo(page, ["* Teléfono 1:", "Teléfono 1:"], "123456789")
            rellenar_campo(page, ["* Email:", "Email:"], "NT@NT.ES")
            rellenar_campo(page, ["* Fecha entrega:", "Fecha entrega:"], fecha_entrega)
            page.keyboard.press("Escape")
            rellenar_campo(page, ["Ref. pedido:"], n_online)
            rellenar_campo(page, ["* Solicitante:", "Solicitante:"], solicitante)
            rellenar_campo(page, ["Notas:"], notas)

            if auto_enviar:
                page.locator('button:has-text("Enviar"), input[value="Enviar"]').first.click()
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(1500)

            captura = page.screenshot(full_page=True)
            browser.close()
            return True, f"¡Pedido {n_online} procesado con éxito en SEPET!", captura
        except Exception as e:
            captura = page.screenshot(full_page=True)
            browser.close()
            return False, str(e), captura

st.title("📦 Automatizador Pedidos MediaMarkt ➔ SEPET")
st.caption("Sube el PDF del cliente y se creará automáticamente en online.sepet.es con RECOGE INSIDE")

archivo = st.file_uploader("1️⃣ Sube el PDF del pedido de MediaMarkt", type=["pdf"])

if archivo is not None:
    datos = extraer_datos_pdf(archivo.read())
    codigos_str = ", ".join([a["codigo"] for a in datos["articulos"]]) if datos["articulos"] else ""

    st.success("✅ PDF leído correctamente. Revisa y pulsa el botón para enviarlo a SEPET:")
    col1, col2 = st.columns(2)
    with col1:
        n_online = st.text_input("Nº Online (Ref. Pedido)", value=datos["n_online"])
        codigo_art = st.text_input("Código(s) de Artículo (Cesta)", value=codigos_str)
        unidades_art = st.number_input("Unidades", min_value=1, value=1)
        fecha_entrega = st.text_input("Fecha Entrega", value=datos["fecha_entrega"])
    with col2:
        notas = st.text_input("Notas / Transporte", value="RECOGE INSIDE")
        solicitante = st.text_input("Solicitante", value="HERRERA")
        usuario = st.text_input("Usuario SEPET", value="AdrianB2B")
        password = st.text_input("Contraseña SEPET", value="adejeb2b", type="password")

    auto_enviar = st.checkbox("Pulsar el botón final 'Enviar' en SEPET automáticamente", value=True)

    if st.button("🚀 2. CREAR PEDIDO EN SEPET AHORA", type="primary", use_container_width=True):
        with st.spinner("Conectando con online.sepet.es y rellenando pedido..."):
            ok, msg, img = crear_pedido_sepet_sync(
                usuario, password, codigo_art, unidades_art, n_online, fecha_entrega, solicitante, notas, auto_enviar
            )
            if ok:
                st.success(msg)
            else:
                st.error("Error: " + msg)
            st.image(img, caption="Captura en tiempo real de online.sepet.es")
