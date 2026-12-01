/* Interfaz web local — JavaScript simple, sin dependencias ni compilación. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("es-EC"));
const pct = (n) => (n === null || n === undefined ? "—" : (n * 100).toFixed(1) + " %");
const ESTADOS = {
  pendiente: "Pendiente", procesando: "Procesando", procesada: "Procesada", requiere_revision: "Requiere revisión",
  inconsistente: "Inconsistente", confirmada: "Confirmada", duplicada: "Duplicada", duplicado: "Duplicado",
  error_procesamiento: "Error de procesamiento", error: "Error", procesado: "Procesado", ignorado: "Otra dignidad (ignorado)",
};
const pretty = (t) => String(t ?? "").replace(/UNICO\.cand\.([A-Z0-9]+)/g, "Lista $1").replace(/\b([A-Z]+)\.cand\.([A-Z0-9]+)/g, "$2")
  .replace(/UNICO\.(blancos|nulos)/g, "$1").replace(/\b([A-Z])\.(blancos|nulos)/g, "$2 ($1)").replace(/total_sufragantes/g, "total de sufragantes");
const badge = (e) => `<span class="badge b-${esc(e)}">${esc(ESTADOS[e] || e)}</span>`;

const state = { proceso: null, procesos: [], seg: { parroquia: "", zona: "", genero: "" } };
try { Object.assign(state.seg, JSON.parse(sessionStorage.getItem("seg") || "{}")); } catch (e) { /* sin almacenamiento */ }
// filtros de segmento (parroquia / zona / género) compartidos entre Revisión y Dashboard
async function segFilters(onChange) {
  const lug = await api(`/procesos/${pid()}/lugares`);
  const pars = [...new Set(lug.map((l) => l.parroquia).filter(Boolean))];
  const zonas = [...new Set(lug.filter((l) => !state.seg.parroquia || l.parroquia === state.seg.parroquia).map((l) => l.zona).filter(Boolean))];
  const html = `<select id="sp" title="Parroquia"><option value="">Todas las parroquias</option>${pars.map((x) => `<option ${x === state.seg.parroquia ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
    <select id="sz" title="Zona"><option value="">Todas las zonas</option>${zonas.map((x) => `<option ${x === state.seg.zona ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
    <select id="sg" title="Género de la mesa"><option value="">Mujeres y hombres</option><option value="F" ${state.seg.genero === "F" ? "selected" : ""}>Solo mesas de mujeres (F)</option><option value="M" ${state.seg.genero === "M" ? "selected" : ""}>Solo mesas de hombres (M)</option></select>`;
  const bind = () => ["#sp", "#sz", "#sg"].forEach((id) => ($(id).onchange = guard(async () => {
    state.seg = { parroquia: $("#sp").value, zona: id === "#sp" ? "" : $("#sz").value, genero: $("#sg").value };
    try { sessionStorage.setItem("seg", JSON.stringify(state.seg)); } catch (e) { /* sin almacenamiento */ }
    await onChange();
  })));
  return { html, bind };
}
const usuario = () => localStorage.getItem("usuario") || "operador";

async function api(path, opts = {}) {
  const headers = { "X-Usuario": usuario(), ...(opts.headers || {}) };
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const r = await fetch("/api" + path, { ...opts, headers });
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = j.detail || msg; } catch (_) { /* sin cuerpo */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r;
}

function toast(msg, err = false) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : "");
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), err ? 7000 : 3000);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const img = (ruta) => (ruta ? "/api/archivo?ruta=" + encodeURIComponent(ruta) : "");
const pid = () => state.proceso?.id;

// ------------------------------------------------------------------ navegación
const routes = {};
let pollTimer = null;
async function render() {
  clearInterval(pollTimer);
  document.onkeydown = null;
  const [r, arg] = (location.hash.replace(/^#\//, "") || "carga").split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.r === r));
  const view = $("#view");
  if (!state.proceso && r !== "procesos" && r !== "sistema") {
    view.innerHTML = `<h1>Bienvenido</h1><p class="hint">Primero cree un proceso electoral.</p><a href="#/procesos"><button class="primary">Crear proceso electoral</button></a>`;
    return;
  }
  try { await (routes[r] || routes.carga)(view, arg); } catch (e) { view.innerHTML = `<p class="badge b-error">${esc(e.message)}</p>`; }
}
window.addEventListener("hashchange", render);

async function loadProcesos() {
  state.procesos = await api("/procesos");
  state.proceso = state.procesos.find((p) => p.activo) || state.procesos[0] || null;
  $("#proceso").innerHTML = state.procesos.map((p) => `<option value="${p.id}" ${p.id === state.proceso?.id ? "selected" : ""}>${esc(p.nombre)}</option>`).join("") || "<option>(sin procesos)</option>";
}
$("#proceso").onchange = guard(async (e) => { await api(`/procesos/${e.target.value}/activar`, { method: "POST" }); await loadProcesos(); render(); });
$("#usuario").value = localStorage.getItem("usuario") || "";
$("#usuario").onchange = (e) => localStorage.setItem("usuario", e.target.value.trim());

// ------------------------------------------------------------------ carga
routes.carga = async (v) => {
  v.innerHTML = `<h1>Carga de actas</h1>
    <p class="hint">Arrastre archivos PDF, JPG, JPEG o PNG (uno o muchos). Pueden contener varias actas por página o páginas de un acta en cualquier orden. Los originales se conservan sin modificar.</p>
    <div class="drop" id="drop">Suelte aquí los archivos o <label style="color:var(--blue);cursor:pointer"><u>selecciónelos</u><input type="file" id="files" multiple accept=".pdf,.jpg,.jpeg,.png" hidden></label></div>
    <div id="upmsg" class="small muted" style="margin:6px 0"></div>
    ${state.proceso.carpeta_entrada ? `<div class="box small row" style="padding:8px 10px"><b>Carpeta de entrada:</b> <span class="mono">${esc(state.proceso.carpeta_entrada)}</span>${state.proceso.entrada_git_pull ? " · git pull automático" : ""}<span class="grow" id="inbox"></span><button id="scan">Revisar ahora</button></div>` : `<p class="small muted">Puede configurar una <a href="#/procesos">carpeta de entrada</a> (p. ej. el repositorio donde llegan las actas) para cargarlas automáticamente.</p>`}
    <h2>Cola de procesamiento</h2>
    <div class="row" style="margin-bottom:6px"><div class="grow"><div class="bar"><div id="gbar" style="width:0"></div></div></div><span id="gtxt" class="small muted"></span></div>
    <table><thead><tr><th>#</th><th>Archivo</th><th>Estado</th><th style="width:180px">Progreso</th><th class="num">Actas</th><th>Mensaje</th><th>Subido</th><th></th></tr></thead><tbody id="docs"></tbody></table>`;
  const drop = $("#drop");
  const send = guard(async (files) => {
    if (!files.length) return;
    $("#upmsg").textContent = `Subiendo ${files.length} archivo(s)…`;
    const fd = new FormData();
    [...files].forEach((f) => fd.append("archivos", f));
    const res = await api(`/procesos/${pid()}/documentos`, { method: "POST", body: fd });
    const dup = res.filter((r) => r.estado !== "pendiente");
    $("#upmsg").textContent = `${res.length - dup.length} en cola` + (dup.length ? ` · ${dup.length} no procesado(s): ` + dup.map((d) => `${d.archivo} (${d.mensaje})`).join("; ") : "");
    refresh();
  });
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); send(e.dataTransfer.files); };
  $("#files").onchange = (e) => send(e.target.files);
  const refresh = async () => {
    const d = await api(`/procesos/${pid()}/documentos`);
    const c = d.conteo; const tot = Object.values(c).reduce((a, b) => a + b, 0);
    const done = (c.procesado || 0) + (c.error || 0) + (c.duplicado || 0);
    $("#gbar").style.width = tot ? (100 * done / tot) + "%" : "0";
    $("#gtxt").textContent = `${done}/${tot} terminados · ${c.pendiente || 0} pendientes · ${c.procesando || 0} procesando · ${c.error || 0} con error`;
    $("#docs").innerHTML = d.items.map((x) => `<tr><td>${x.id}</td><td>${esc(x.nombre_archivo)}</td><td>${badge(x.estado)}</td>
      <td><div class="bar"><div style="width:${(x.progreso || 0) * 100}%"></div></div></td><td class="num">${x.actas}</td>
      <td class="small">${esc(x.mensaje || "")}</td><td class="small muted">${esc((x.subido_en || "").replace("T", " ").slice(0, 16))}</td>
      <td>${["procesado", "error"].includes(x.estado) ? `<button class="small" data-re="${x.id}">Reprocesar</button>` : ""}</td></tr>`).join("");
    v.querySelectorAll("[data-re]").forEach((b) => (b.onclick = guard(async () => { await api(`/documentos/${b.dataset.re}/reprocesar`, { method: "POST" }); refresh(); })));
  };
  const inboxTxt = (st) => { if (!$("#inbox")) return; $("#inbox").innerHTML = st.revisado ? ` Última revisión ${esc(st.revisado.replace("T", " ").slice(11))}: <b>${st.nuevos ?? 0}</b> nuevo(s)${st.git ? " · git " + esc(st.git) : ""}${String(st.estado).startsWith("error") ? ` <span style="color:var(--red)">${esc(st.estado)}</span>` : ""}` : " Aún no revisada"; };
  $("#scan") && ($("#scan").onclick = guard(async () => { $("#inbox").textContent = " Revisando…"; inboxTxt(await api(`/procesos/${pid()}/entrada/revisar`, { method: "POST" })); refresh(); }));
  if ($("#inbox")) inboxTxt(await api(`/procesos/${pid()}/entrada`));
  await refresh();
  pollTimer = setInterval(() => { refresh().catch(() => {}); $("#inbox") && api(`/procesos/${pid()}/entrada`).then(inboxTxt).catch(() => {}); }, 3000);
};

// ------------------------------------------------------------------ revisión: lista
routes.revision = async (v, arg) => {
  if (arg) { const [aid, pg] = arg.split("p"); return reviewDetail(v, Number(aid), pg ? Number(pg) : null); }
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const estado = params.get("estado") || "requiere_revision,inconsistente,procesada";
  const digs = await api(`/procesos/${pid()}/dignidades`);
  const draw = async () => {
    const q = new URLSearchParams({ estado: $("#fe").value, dignidad: $("#fd").value, q: $("#fq").value, junta: $("#fj").value, ...state.seg });
    const d = await api(`/procesos/${pid()}/actas?` + q);
    $("#cnt").innerHTML = Object.entries(d.conteo).map(([k, n]) => k === "duplicada" && n ? `<a href="javascript:void 0" id="vdup">${badge(k)} ${n} páginas — ver cuáles</a>` : `${badge(k)} ${n}`).join(" &nbsp; ");
    $("#vdup") && ($("#vdup").onclick = guard(showDups));
    $("#tb").innerHTML = d.items.map((a) => `<tr class="click" data-id="${a.id}"><td>${a.id}</td><td>${esc(a.dignidad_codigo)}</td>
      <td>${esc(a.provincia || "—")} / ${esc(a.canton || "—")} / ${esc(a.parroquia || "—")}</td><td>${esc(a.zona || "")}</td>
      <td>${esc(a.junta_numero || "—")} ${esc(a.genero || "")}</td><td class="num">${a.paginas_recibidas}/${a.paginas_esperadas || 1}${a.paginas_duplicadas ? ` <span class="badge b-duplicada">+${a.paginas_duplicadas} dup.</span>` : ""}</td>
      <td class="num">${a.campos_confirmados}/${a.campos}</td><td class="num">${a.campos_alerta || ""}</td>
      <td>${badge(a.estado)}</td><td class="small">${esc(a.fallas.join(", "))} ${esc((a.incidencias || []).map((i) => i.code).join(", "))}</td></tr>`).join("") || `<tr><td colspan="10" class="muted">Sin actas en este filtro.</td></tr>`;
    v.querySelectorAll("tr[data-id]").forEach((tr) => (tr.onclick = () => (location.hash = `#/revision/${tr.dataset.id}`)));
  };
  const seg = await segFilters(() => routes.revision(v));
  async function showDups() {
    const rows = await api(`/procesos/${pid()}/duplicadas`);
    const id = (x) => x.ident_leida || {};
    $("#dups").innerHTML = `<div class="box"><h2 style="margin-top:0">Páginas duplicadas (no suman)</h2>
      <p class="small">Cada una quedó unida a un acta porque se leyó la <b>misma junta, género y parroquia</b>. Verifique en el escaneo que de verdad sea la misma junta. Si es otra, ábrala y corrija su identificación: pasa a su propia acta.</p>
      <table><thead><tr><th>Archivo</th><th>Leído en esta página</th><th>Unida al acta</th><th>Estado del acta</th><th></th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td>${esc(x.archivo)} <span class="muted small">pág. ${x.pagina}</span></td>
        <td class="small">${esc(id(x).parroquia || "?")} · junta ${esc(id(x).junta || "?")} ${esc(id(x).genero || "")} · código ${esc(x.codigo_leido || "—")}</td>
        <td class="small"><a href="#/revision/${x.acta_id}">#${x.acta_id}</a> ${esc(x.acta || "")} · código ${esc(x.acta_codigo || "—")}${x.archivo_original ? `<br><span class="muted">igual a: ${esc(x.archivo_original)}</span>` : ""}</td>
        <td>${badge(x.acta_estado || "")}${x.valores_distintos ? ' <span class="badge b-error">números distintos</span>' : ""}${x.codigo_leido && x.acta_codigo && x.codigo_leido !== x.acta_codigo ? ' <span class="badge b-requiere_revision">otro código</span>' : ""}</td>
        <td><a href="#/revision/${x.acta_id}p${x.pagina_id}"><button>Ver / corregir</button></a></td></tr>`).join("") || '<tr><td colspan="5" class="muted">No hay páginas duplicadas.</td></tr>'}</tbody></table></div>`;
    $("#dups").scrollIntoView({ behavior: "smooth" });
  }
  v.innerHTML = `<h1>Revisión documental</h1><p class="hint">Solo las actas confirmadas entran al consolidado. Abra un acta para validar, corregir y confirmar.</p>
    <div class="row" style="margin-bottom:8px">
      <select id="fe">${[["requiere_revision,inconsistente,procesada", "Por revisar"], ["requiere_revision", "Requiere revisión"], ["inconsistente", "Inconsistentes"], ["procesada", "Procesadas"], ["confirmada", "Confirmadas"], ["error_procesamiento", "Con error"], ["", "Todas"]].map(([k, t]) => `<option value="${k}" ${k === estado ? "selected" : ""}>${t}</option>`).join("")}</select>
      <select id="fd"><option value="">Todas las dignidades</option>${digs.map((d) => `<option value="${esc(d.codigo)}">${esc(d.nombre)}</option>`).join("")}</select>
      ${seg.html}<input id="fj" placeholder="Junta N°" style="width:90px">
      <input id="fq" placeholder="Buscar provincia, cantón, parroquia, junta, código" class="grow">
    </div>
    <div id="cnt" class="small" style="margin-bottom:8px"></div><div id="dups"></div>
    <table><thead><tr><th>Acta</th><th>Dignidad</th><th>Provincia / Cantón / Parroquia</th><th>Zona</th><th>Junta</th><th class="num">Páginas</th><th class="num">Confirmados</th><th class="num">Alertas</th><th>Estado</th><th>Observaciones</th></tr></thead><tbody id="tb"></tbody></table>`;
  ["#fe", "#fd"].forEach((s) => ($(s).onchange = guard(draw)));
  let t; seg.bind(); $("#fj").oninput = () => { clearTimeout(t); t = setTimeout(guard(draw), 300); };
  $("#fq").oninput = () => { clearTimeout(t); t = setTimeout(guard(draw), 300); };
  await draw();
};

// ------------------------------------------------------------------ revisión: detalle
async function reviewDetail(v, id, paginaInicial = null) {
  let a = await api(`/actas/${id}`);
  let opciones = (await api(`/actas/${id}/opciones`)).candidatos;
  let sel = 0, zoom = 1, pageId = paginaInicial, rot = 0;
  let follow = !paginaInicial;  // al abrir una página concreta (p. ej. una duplicada) no saltar a la del primer campo
  let vista = "original";
  try { vista = localStorage.getItem("vista") || "original"; } catch (e) { /* sin almacenamiento */ }
  const active = () => a.campos_detalle.filter((c) => !c.inactivo);
  const pages = () => a.paginas;
  const NOFLAG = ["celda_inferida", "nombre_unificado", "agregado_manual", "candidato_asignado_manual", "descartada"];
  const realFlags = (c) => (c.flags || []).filter((f) => !NOFLAG.includes(f) && !f.startsWith("letras:"));
  const fieldName = (c) => c.tipo === "candidato" ? (["nombre_impreso", "manual"].includes(c.etiqueta_fuente) ? (c.nombre_impreso || c.etiqueta) : `${c.grupo !== "UNICO" ? c.grupo + " · " : ""}${c.etiqueta}`) : ({ total_sufragantes: "Total de sufragantes", blancos: "Votos blancos", nulos: "Votos nulos" }[c.tipo] + (c.grupo && c.grupo !== "UNICO" ? ` (${c.grupo})` : ""));

  function drawImage() {
    const p = pages().find((x) => x.id === pageId) || pages()[0];
    if (!p) { $("#viewer").innerHTML = "<p class='muted' style='padding:12px'>Sin imagen</p>"; return; }
    pageId = p.id;
    const dupOf = p.estado === "duplicada" ? pages().find((x) => x.id === p.duplicada_de) : null;
    $("#dupnote").innerHTML = p.estado === "duplicada" ? `<div class="small" style="padding:6px 8px;margin-bottom:6px;border:1px solid #fde68a;background:#fffbeb;border-radius:6px">
      <b>Esta página NO suma:</b> quedó como copia repetida${dupOf ? ` de la pág. ${dupOf.pagina_num ?? "?"} (${esc(dupOf.documento)})` : ""} de esta acta, porque se leyó la misma junta, género y parroquia.
      Si en el escaneo es <b>otra junta</b>, corrija su número / género / parroquia en «Identificación y páginas» (abajo a la derecha) y pulse «Guardar y reagrupar»: pasa a su propia acta. Se puede aunque esta acta ya esté confirmada.</div>` : "";
    const fs = a.campos_detalle.filter((c) => c.pagina_id === p.id && c.bbox);
    const modo = `<span class="grow"></span><a href="javascript:void 0" data-vista="original" class="${vista === "original" ? "active" : ""}">Escaneo original</a><a href="javascript:void 0" data-vista="procesada" class="${vista === "procesada" ? "active" : ""}">Procesada (con recuadros)</a>`;
    if (vista === "original" || !p.imagen_normalizada) {
      // la imagen TAL COMO SE SUBIÓ: para leerla a simple vista cuando la lectura automática falló
      $("#viewer").innerHTML = `<div class="wrap" style="width:${zoom * 100}%"><canvas id="cv" style="width:100%;display:block"></canvas></div>`;
      const im = new Image();
      im.onload = () => {
        const cv = $("#cv"); if (!cv) return; const r = ((rot % 360) + 360) % 360; const sw = r % 180 !== 0;
        cv.width = sw ? im.height : im.width; cv.height = sw ? im.width : im.height;
        const ctx = cv.getContext("2d"); ctx.translate(cv.width / 2, cv.height / 2); ctx.rotate((r * Math.PI) / 180); ctx.drawImage(im, -im.width / 2, -im.height / 2);
      };
      im.onerror = () => { im.onerror = null; im.src = img(p.imagen_original || p.imagen_normalizada); };  // archivo ya no disponible
      im.src = `/api/paginas/${p.id}/escaneo`;
    } else $("#viewer").innerHTML = `<div class="wrap" style="width:${zoom * 100}%"><img src="${img(p.imagen_normalizada || p.imagen_original)}">
      ${fs.map((c) => { const [x0, y0, x1, y1] = c.bbox; const i = a.campos_detalle.indexOf(c);
        return `<div class="fx ${c.valor_reconocido === null || realFlags(c).length ? "bad" : ""}" data-i="${i}" title="${esc(fieldName(c))}" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%"></div>`; }).join("")}
      <div class="hl" id="hl" style="display:none"></div></div>`;
    $("#viewer").querySelectorAll(".fx").forEach((d) => (d.onclick = () => { const k = active().indexOf(a.campos_detalle[d.dataset.i]); if (k >= 0) select(k); }));
    $("#ptabs").innerHTML = pages().map((x) => `<a href="javascript:void 0" data-p="${x.id}" class="${x.id === pageId ? "active" : ""}">Pág. ${x.pagina_num ?? "?"}${x.paginas_total ? "/" + x.paginas_total : ""} ${x.estado === "duplicada" ? "(duplicada)" : ""}</a>`).join("") +
      modo + (vista === "original" ? `<a href="javascript:void 0" id="vrot" title="Girar la imagen">↻ girar</a>` : "") +
      `<a href="javascript:void 0" id="vorig" class="small">abrir aparte</a><a href="javascript:void 0" id="vdiag" class="small">diagnóstico</a>`;
    $("#ptabs").querySelectorAll("[data-vista]").forEach((t) => (t.onclick = () => { vista = t.dataset.vista; try { localStorage.setItem("vista", vista); } catch (e) { /* */ } drawImage(); }));
    $("#vrot") && ($("#vrot").onclick = () => { rot += 90; drawImage(); });
    $("#ptabs").querySelectorAll("[data-p]").forEach((t) => (t.onclick = () => { pageId = Number(t.dataset.p); drawImage(); }));
    $("#vorig").onclick = () => window.open(`/api/paginas/${p.id}/escaneo`);
    $("#vdiag").onclick = () => window.open(img(p.imagen_diagnostico));
    highlight();
  }
  function highlight() {
    const c = active()[sel]; const hl = $("#hl");
    if (vista === "original") { if (follow && c && c.pagina_id && c.pagina_id !== pageId) { pageId = c.pagina_id; drawImage(); return; } document.querySelectorAll(".fields tr[data-k]").forEach((tr) => tr.classList.toggle("sel", Number(tr.dataset.k) === sel)); $(`.fields tr[data-k="${sel}"]`)?.scrollIntoView({ block: "nearest" }); return; }
    document.querySelectorAll(".fields tr[data-k]").forEach((tr) => tr.classList.toggle("sel", Number(tr.dataset.k) === sel));
    if (!c || !hl) return;
    if (c.pagina_id !== pageId) { if (!follow) return; pageId = c.pagina_id; drawImage(); return; }
    if (!c.bbox) { hl.style.display = "none"; return; }
    const [x0, y0, x1, y1] = c.bbox;
    Object.assign(hl.style, { display: "block", left: x0 * 100 + "%", top: y0 * 100 + "%", width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%" });
    const tr = $(`.fields tr[data-k="${sel}"]`); tr?.scrollIntoView({ block: "nearest" });
    const vw = $("#viewer"); const wrap = $(".wrap", vw);
    if (wrap) { const H = wrap.offsetHeight, W = wrap.offsetWidth; vw.scrollTo({ top: y0 * H - vw.clientHeight / 2, left: x0 * W - vw.clientWidth / 3, behavior: "smooth" }); }
  }
  function select(i) { follow = true; sel = Math.max(0, Math.min(active().length - 1, i)); highlight(); $(`.fields tr[data-k="${sel}"] input`)?.focus(); }

  function drawFields() {
    const locked = a.estado === "confirmada";
    const rows = active().map((c, k) => {
      const fl = realFlags(c);
      const sub = c.candidato || (["nombre_impreso", "manual"].includes(c.etiqueta_fuente) ? "" : c.nombre_impreso || "");
      const known = opciones.some((o) => o.grupo === (c.grupo || "UNICO") && o.etiqueta === c.etiqueta);
      const asig = c.tipo === "candidato" && !locked && opciones.length ? `<select class="asig small" data-id="${c.id}" title="¿De qué candidatura es esta fila?">
          ${known ? "" : `<option value="">⚠ elegir candidatura…</option>`}${opciones.map((o, j) => `<option value="${j}" ${o.grupo === (c.grupo || "UNICO") && o.etiqueta === c.etiqueta ? "selected" : ""}>${esc(o.nombre)}</option>`).join("")}</select>` : "";
      const manual = (c.flags || []).includes("agregado_manual") ? ' <span class="badge b-requiere_revision">agregada a mano</span>' : (c.flags || []).includes("candidato_asignado_manual") ? ' <span class="small muted">(asignada a mano)</span>' : "";
      return `<tr data-k="${k}"><td>${asig ? "" : esc(fieldName(c))}${asig}${manual}${locked ? "" : ` <button class="small xrow" data-id="${c.id}" title="Descartar esta fila (no corresponde al acta)">✕</button>`}${asig ? "" : `<div class="small muted">${esc(sub)}${c.organizacion ? " · " + esc(c.organizacion) : ""}</div>`}${fl.length ? `<div class="flags">${esc(fl.join(", "))}</div>` : ""}</td>
        <td>${c.recorte ? `<img class="crop" src="${img(c.recorte)}">` : ""}</td>
        <td class="mono">${esc(c.raw ?? "")}${c.region_texto !== null && c.region_texto !== undefined ? `<div class="small muted">${(c.flags || []).some((f) => f.startsWith("letras:")) ? "letras" : "reg"}: ${esc(c.region_texto)}</div>` : ""}</td>
        <td class="num">${c.valor_reconocido ?? "<span class='muted'>—</span>"}<div class="small muted">${c.confianza ? (c.confianza * 100).toFixed(0) + "%" : ""}</div></td>
        <td><input class="val" data-id="${c.id}" value="${c.valor_confirmado ?? ""}" placeholder="${c.valor_reconocido ?? c.valor_sugerido ?? ""}" ${locked ? "disabled" : ""}></td>
        <td>${c.estado_revision === "pendiente" ? "" : badge(c.estado_revision === "confirmado" ? "ok" : "requiere_revision").replace(/>.*</, ">" + (c.estado_revision === "confirmado" ? "✓" : "corregido") + "<")}</td></tr>`;
    }).join("");
    $("#ftable").innerHTML = rows;
    drawExtra(locked);
    v.querySelectorAll(".fields tr[data-k]").forEach((tr) => (tr.onclick = (e) => { if (!["INPUT", "SELECT", "BUTTON", "OPTION"].includes(e.target.tagName)) select(Number(tr.dataset.k)); }));
    v.querySelectorAll("select.asig").forEach((s) => (s.onchange = guard(async () => {
      if (s.value === "") return;
      const o = opciones[Number(s.value)];
      try { await api(`/campos/${s.dataset.id}/candidato`, { method: "PUT", json: { grupo: o.grupo, etiqueta: o.etiqueta, nombre: o.nombre } }); }
      catch (e) { await reload(); throw e; }  // vuelve a mostrar la asignación real
      toast(`Fila asignada a ${o.nombre}`); await reload();
    })));
    v.querySelectorAll("button.xrow").forEach((b) => (b.onclick = guard(async () => {
      const m = prompt("¿Descartar esta fila? Deja de contar (se puede restaurar). Motivo:", "No corresponde al acta");
      if (m === null) return;
      await api(`/campos/${b.dataset.id}/descartar`, { method: "POST", json: { motivo: m } }); await reload();
    })));
    v.querySelectorAll("input.val").forEach((inp) => {
      inp.onfocus = () => { const k = Number(inp.closest("tr").dataset.k); if (k !== sel) { sel = k; highlight(); } };
      inp.onkeydown = guard(async (e) => {
        if (e.key === "Enter" && !e.ctrlKey) {
          e.preventDefault();
          const c = active()[sel]; const txt = inp.value.trim();
          if (txt === "" && c.valor_reconocido === null) { toast("Este campo no tiene valor reconocido: escriba el valor del acta.", true); return; }
          const valor = txt === "" ? null : Number(txt);
          if (txt !== "" && (!Number.isInteger(valor) || valor < 0)) { toast("Valor inválido", true); return; }
          const accion = valor === null || valor === c.valor_reconocido ? "confirmar" : "corregir";
          let motivo = null;
          if (accion === "corregir" && c.valor_reconocido !== null) motivo = "Corrección: lectura " + c.valor_reconocido + " → " + valor;
          await saveField(c, accion, valor, motivo);
          select(sel + 1);
        } else if (e.key === "ArrowDown") { e.preventDefault(); select(sel + 1); }
        else if (e.key === "ArrowUp") { e.preventDefault(); select(sel - 1); }
        else if (e.key === "Escape") { e.preventDefault(); const c = active()[sel]; if (c.valor_confirmado !== null) await saveField(c, "limpiar", null, null); }
      });
    });
  }
  async function reload() {
    a = await api(`/actas/${a.id}`);
    opciones = (await api(`/actas/${a.id}/opciones`)).candidatos;
    sel = Math.min(sel, Math.max(0, active().length - 1));
    drawFields(); drawStatus(); drawImage();
  }
  function drawExtra(locked) {
    const box = $("#fextra"); if (!box) return;
    const act = active();
    const have = new Set(act.map((c) => c.clave));
    const opts = [];
    if (!have.has("total_sufragantes")) opts.push({ tipo: "total_sufragantes", nombre: "Total de sufragantes" });
    if (!act.some((c) => c.tipo === "blancos")) opts.push({ tipo: "blancos", grupo: "UNICO", nombre: "Votos blancos" });
    if (!act.some((c) => c.tipo === "nulos")) opts.push({ tipo: "nulos", grupo: "UNICO", nombre: "Votos nulos" });
    opciones.forEach((o) => { if (!have.has(`${o.grupo}.cand.${o.etiqueta}`)) opts.push({ tipo: "candidato", ...o }); });
    const desc = a.campos_detalle.filter((c) => c.descartada);
    box.innerHTML = locked ? "" : `<div class="row small" style="gap:6px;flex-wrap:wrap"><b>Agregar fila que no se leyó:</b>
        <select id="nf">${opts.map((o, j) => `<option value="${j}">${esc(o.nombre)}</option>`).join("")}<option value="otro">Otro nombre…</option></select>
        <input id="nv" placeholder="votos" style="width:70px" inputmode="numeric"><button id="nb">Agregar</button></div>
      ${opciones.length ? "" : `<div class="small muted">No hay candidatos cargados para esta dignidad: cárguelos en «Organizaciones y candidatos» (Colimes: docs/colimes/candidatos_alcalde_colimes.csv) para poder elegirlos.</div>`}
      ${desc.length ? `<div class="small" style="margin-top:4px">Filas descartadas: ${desc.map((c) => `${esc(fieldName(c))} (${c.valor_confirmado ?? c.valor_reconocido ?? "—"}) <button class="small rrow" data-id="${c.id}">restaurar</button>`).join(" · ")}</div>` : ""}`;
    if (locked) return;
    $("#nb").onclick = guard(async () => {
      let o = $("#nf").value === "otro" ? null : opts[Number($("#nf").value)];
      if (!o) { const n = prompt("Nombre de la candidatura tal como figura en el acta:"); if (!n) return; o = { tipo: "candidato", grupo: "UNICO", nombre: n.trim().toUpperCase() }; }
      const valor = Number($("#nv").value.trim());
      if ($("#nv").value.trim() === "" || !Number.isInteger(valor) || valor < 0) { toast("Escriba los votos que figuran en el acta", true); return; }
      await api(`/actas/${a.id}/filas`, { method: "POST", json: { tipo: o.tipo, grupo: o.grupo, etiqueta: o.etiqueta, nombre: o.nombre, valor, pagina_id: pageId } });
      toast(`Fila agregada: ${o.nombre} = ${valor}`); await reload();
    });
    v.querySelectorAll("button.rrow").forEach((b) => (b.onclick = guard(async () => {
      await api(`/campos/${b.dataset.id}/descartar`, { method: "POST", json: { restaurar: true } }); await reload();
    })));
  }
  async function saveField(c, accion, valor, motivo) {
    const r = await api(`/campos/${c.id}`, { method: "PUT", json: { accion, valor, motivo } });
    Object.assign(c, r.campo);
    a = { ...a, ...r.acta, validacion: r.validacion };
    drawFields(); drawStatus(); highlight();
  }
  function diagBox() {
    const items = (a.validacion || []).filter((f) => f.enabled !== false && f.detail && (f.detail.mensaje || f.detail.valor_deducido) && f.status !== "ok");
    if (!items.length) return "";
    return `<div style="margin-top:8px;border:1px solid #fecaca;background:var(--red-soft);border-radius:8px;padding:8px 10px">
      <b style="color:var(--red)">Las cuentas no cuadran</b>${items.map((f) => {
        const d = f.detail; const sug = (d.sugerencias || []).slice(0, 3);
        return `<div class="small" style="margin-top:4px"><b>${esc(f.description)}</b><br>${esc(pretty(d.mensaje || d.valor_deducido.mensaje))}
          ${sug.length ? "<br>" + sug.map((x) => `<button class="small" data-sug="${esc(x.campo)}|${x.valor_sugerido}${x.segundo ? `|${esc(x.segundo.campo)}|${x.segundo.valor_sugerido}` : ""}">Revisar ${esc(pretty(x.campo))}: ${String(x.valor_actual).padStart(3, "0")} → ${String(x.valor_sugerido).padStart(3, "0")}${x.segundo ? ` y ${esc(pretty(x.segundo.campo))}: ${String(x.segundo.valor_actual).padStart(3, "0")} → ${String(x.segundo.valor_sugerido).padStart(3, "0")}` : ""}</button>`).join(" ") : ""}
          ${d.valor_deducido && d.valor_deducido.posible ? `<br><button class="small" data-sug="${esc(d.valor_deducido.campo)}|${d.valor_deducido.valor}">Revisar ${esc(pretty(d.valor_deducido.campo))}: debería ser ${d.valor_deducido.valor}</button>` : ""}</div>`;
      }).join("")}<div class="small muted" style="margin-top:4px">Son sugerencias: nada se cambia sin su confirmación. Si el acta física está mal escrita, confirme lo escrito y registre la observación.</div></div>`;
  }
  function drawStatus() {
    const vrows = (a.validacion || []).map((f) => `<tr><td>${badge(f.status)}</td><td class="small">${esc(f.description)}${f.requires_verification ? ' <span class="badge b-requiere_revision">regla sin verificar</span>' : ""}</td><td class="small mono">${f.detail ? esc(JSON.stringify(f.detail)) : ""}</td></tr>`).join("");
    const inc = (a.incidencias || []).map((i) => i.code === "mismos_votos_que_otra_acta"
      ? `<div style="margin:4px 0;padding:6px 8px;border:1px solid #fecaca;background:var(--red-soft);border-radius:6px" class="small"><b style="color:var(--red)">Posible acta duplicada:</b> ${esc(i.detalle)}. Si es la misma acta subida dos veces con la mesa mal leída, corrija la identificación abajo; no la confirme. <a href="#/revision/${i.acta}">Ver la otra acta</a></div>`
      : `<span class="badge b-requiere_revision">${esc(i.code)}</span>`).join(" ");
    $("#status").innerHTML = `<div class="row"><b>Acta #${a.id}</b> ${badge(a.estado)} <span class="muted">${esc(a.dignidad_codigo)} · ${esc(a.provincia || "?")} / ${esc(a.canton || "?")} / ${esc(a.parroquia || "?")} · ${esc(a.zona || "")} · Junta ${esc(a.junta_numero || "?")} ${esc(a.genero || "")}</span>
      <span class="muted">· Código ${esc(a.codigo_acta || "—")} · Electores ${fmt(a.electores)}</span><span class="grow"></span>
      <span class="small">${a.campos_confirmados}/${a.campos} confirmados</span>
      ${a.estado === "confirmada" ? `<button id="reabrir">Reabrir</button>` : `<button class="primary" id="confirmar">Confirmar acta (Ctrl+Enter)</button>`}
      <button id="sig">Siguiente (Ctrl+→)</button></div>
      <div style="margin-top:6px">${inc}</div>${diagBox()}
      ${a.dignidad && !a.dignidad.reglas_verificadas ? `<p class="small" style="color:var(--amber)">Las reglas de esta dignidad no están verificadas: la confirmación definitiva está bloqueada (Dignidades y reglas).</p>` : ""}
      <details style="margin-top:6px"><summary class="small">Validación (${(a.validacion || []).filter((f) => f.status === "falla").length} fallas)</summary><table>${vrows}</table></details>`;
    v.querySelectorAll("[data-sug]").forEach((b) => (b.onclick = () => {
      const parts = b.dataset.sug.split("|"); let first = -1;
      for (let i = 0; i < parts.length; i += 2) {
        const k = active().findIndex((c) => c.clave === parts[i]); if (k < 0) continue;
        $(`.fields tr[data-k="${k}"] input.val`).value = parts[i + 1]; if (first < 0) first = k;
      }
      if (first < 0) return; select(first); $(`.fields tr[data-k="${first}"] input.val`).select();
      toast(parts.length > 2 ? "Valores sugeridos cargados en las dos filas. Verifique cada una en la imagen y pulse Enter en cada una." : "Valor sugerido cargado. Verifique en la imagen y pulse Enter para aceptarlo, o escriba otro.");
    }));
    $("#confirmar") && ($("#confirmar").onclick = guard(confirmActa));
    $("#reabrir") && ($("#reabrir").onclick = guard(async () => { const m = prompt("Motivo para reabrir el acta:"); if (m === null) return; await api(`/actas/${a.id}/reabrir`, { method: "POST", json: { motivo: m } }); reviewDetail(v, a.id); }));
    $("#sig").onclick = guard(nextActa);
  }
  async function confirmActa() {
    try { await api(`/actas/${a.id}/confirmar`, { method: "POST", json: {} }); }
    catch (e) {
      if (!/no cuadra|mismos votos/.test(e.message)) throw e;
      const m = prompt(e.message + "\n\nObservación (obligatoria) para confirmar el acta tal como está escrita:");
      if (!m) return;
      await api(`/actas/${a.id}/confirmar`, { method: "POST", json: { motivo: m } });
    }
    toast("Acta confirmada"); await nextActa();
  }
  async function nextActa() { const n = await api(`/actas/${a.id}/siguiente`); if (n.id) location.hash = `#/revision/${n.id}`; else { toast("No hay más actas por revisar"); location.hash = "#/revision"; } }

  v.innerHTML = `<div id="status" class="box" style="padding:8px 10px;margin-bottom:8px"></div>
    <div class="review">
      <div style="display:flex;flex-direction:column;min-height:0"><div class="tabs" id="ptabs"></div>
        <div class="row small muted" style="margin:-6px 0 4px">Zoom <button id="zm">−</button><button id="zp">+</button> · <kbd>↑</kbd><kbd>↓</kbd> navegar · <kbd>Enter</kbd> confirmar/corregir · <kbd>Esc</kbd> deshacer · <kbd>Ctrl</kbd>+<kbd>Enter</kbd> confirmar acta</div>
        <div id="dupnote"></div><div class="viewer" id="viewer" style="flex:1"></div></div>
      <div style="display:flex;flex-direction:column;min-height:0">
        <div class="fields" style="flex:1"><table><thead><tr><th>Campo</th><th>Recorte</th><th>Lectura</th><th class="num">Reconocido</th><th>Confirmado</th><th></th></tr></thead><tbody id="ftable"></tbody></table><div id="fextra" style="padding:6px 4px"></div></div>
        <details class="box small" style="margin:8px 0 0" ${pages().some((x) => x.id === paginaInicial && x.estado === "duplicada") ? "open" : ""}><summary>Identificación y páginas (corregir)</summary><div id="ident"></div></details>
        <details class="box small" style="margin:8px 0 0"><summary>Historial de modificaciones (${a.historial.length})</summary>
          <table>${a.historial.map((h) => `<tr><td>${esc(h.fecha.replace("T", " ").slice(0, 19))}</td><td>${esc(h.usuario)}</td><td>${esc(h.clave)}</td><td>${h.valor_anterior ?? "—"} → ${h.valor_nuevo ?? "—"}</td><td>${esc(h.accion)}</td><td>${esc(h.motivo || "")}</td></tr>`).join("")}</table></details>
      </div></div>`;
  $("#ident").innerHTML = pages().map((p) => `<div style="margin:6px 0"><b>Página #${p.id}</b> (${esc(p.documento)}, pág. ${p.page_index + 1}, acta ${p.sub_index + 1}) ${badge(p.estado)} <span class="muted">plantilla ${esc(p.plantilla_id)} · ${(p.confianza_plantilla * 100).toFixed(0)}% · rotación ${p.rotacion}°</span>
    <div class="form" style="margin-top:4px">${["provincia", "canton", "circunscripcion", "parroquia", "zona", "junta", "genero"].map((k) => `<label>${k}</label><input data-p="${p.id}" data-k="${k}" value="${esc((p.ident || {})[k] || "")}">`).join("")}
    <label>página / total</label><div class="row"><input data-p="${p.id}" data-k="pagina_num" value="${p.pagina_num ?? ""}" style="width:60px"> de <input data-p="${p.id}" data-k="paginas_total" value="${p.paginas_total ?? ""}" style="width:60px"></div>
    <span></span><button data-save="${p.id}">Guardar y reagrupar</button></div></div>`).join("");
  v.querySelectorAll("[data-save]").forEach((b) => (b.onclick = guard(async () => {
    const cambios = {}; v.querySelectorAll(`#ident input[data-p="${b.dataset.save}"]`).forEach((i) => (cambios[i.dataset.k] = i.value.trim()));
    const r = await api(`/paginas/${b.dataset.save}`, { method: "PUT", json: { cambios } });
    toast("Página reasignada"); location.hash = `#/revision/${r.acta_id}`; if (r.acta_id === a.id) reviewDetail(v, a.id);
  })));
  $("#zm").onclick = () => { zoom = Math.max(1, zoom - 0.5); drawImage(); };
  $("#zp").onclick = () => { zoom = Math.min(4, zoom + 0.5); drawImage(); };
  document.onkeydown = (e) => {
    if (e.ctrlKey && e.key === "Enter") { e.preventDefault(); a.estado !== "confirmada" && guard(confirmActa)(); }
    if (e.ctrlKey && e.key === "ArrowRight") { e.preventDefault(); guard(nextActa)(); }
  };
  drawStatus(); drawFields(); drawImage();
  const firstPending = active().findIndex((c) => c.valor_confirmado === null);
  if (paginaInicial) { sel = Math.max(0, firstPending); highlight(); } else select(firstPending >= 0 ? firstPending : 0);
}

// ------------------------------------------------------------------ dashboard
routes.dashboard = async (v) => {
  const seg = await segFilters(() => routes.dashboard(v));
  const d = await api(`/procesos/${pid()}/dashboard?` + new URLSearchParams(state.seg));
  const bars = (rows, label, val) => { const mx = Math.max(1, ...rows.map(val)); return rows.map((r) => `<div class="hbar"><div class="t" title="${esc(label(r))}">${esc(label(r))}</div><div class="bar" style="height:14px"><div style="width:${100 * val(r) / mx}%"></div></div><div class="n">${fmt(val(r))}</div></div>`).join(""); };
  v.innerHTML = `<h1>Dashboard</h1><p class="hint">Solo actas confirmadas suman votos. Cada dignidad se reporta por separado: los sufragantes no se suman entre dignidades. Generado ${esc(d.generado.replace("T", " "))}.</p>
    <div class="row" style="margin-bottom:8px"><b class="small">Ver:</b> ${seg.html}${Object.keys(d.filtros || {}).length ? '<span class="small" style="color:var(--amber)">Mostrando solo una parte del territorio</span>' : ""}</div>` +
    (d.dignidades.map((g) => `<div class="box"><div class="row"><h2 style="margin:0">${esc(g.nombre)}</h2><span class="badge">${esc(g.tipo)}</span>${g.reglas_verificadas ? "" : '<span class="badge b-requiere_revision">reglas sin verificar</span>'}</div>
      <div class="kpis" style="margin-top:10px">
        ${[["Actas esperadas", g.actas_esperadas || "— (cargue el padrón)"], ["Recibidas", g.actas_recibidas], ["Confirmadas", g.actas_confirmadas], ["Faltantes", g.actas_faltantes], ["Inconsistentes", g.actas_inconsistentes], ["Pendientes de revisión", g.actas_pendientes_revision], ["Avance", pct(g.avance)], ["Electores habilitados", fmt(g.electores_habilitados)], ["Sufragantes (confirmadas)", fmt(g.sufragantes)], ["Participación", pct(g.participacion)], ...(g.proyeccion_sufragantes ? [["Proyección de sufragantes", fmt(g.proyeccion_sufragantes)]] : []), ...(g.votos_validos !== null ? [["Votos válidos", fmt(g.votos_validos)]] : [])].map(([l, n]) => `<div class="kpi"><div class="l">${l}</div><div class="v">${typeof n === "number" ? fmt(n) : esc(n)}</div></div>`).join("")}
      </div>
      ${g.fuente_esperadas ? `<div class="small muted">Actas esperadas según ${{ proceso: "total de juntas del proceso", padron: "padrón de juntas", dignidad: "valor fijado en la dignidad" }[g.fuente_esperadas]}</div>` : '<div class="small" style="color:var(--amber)">Configure las juntas esperadas en Procesos electorales para calcular faltantes y avance.</div>'}
      ${(g.avisos || []).map((x) => `<div class="small" style="color:var(--red)">⚠ ${esc(x)}</div>`).join("")}
      <div class="bar" style="margin:4px 0 12px"><div style="width:${(g.avance || 0) * 100}%"></div></div>
      <div class="grid2"><div><h2>Resultados por candidato</h2>${g.resultados.length ? bars(g.resultados, (r) => `${r.grupo !== "UNICO" ? r.grupo + " · " : ""}${r.etiqueta.length > 6 && r.nombre ? "" : r.etiqueta + " "}${r.nombre || ""}`, (r) => r.votos) : '<p class="muted">Sin actas confirmadas.</p>'}</div>
      <div><h2>Blancos y nulos${g.tipo === "pluripersonal" ? " por grupo" : ""}</h2><table><thead><tr><th>Grupo</th><th class="num">Votos candidatos</th><th class="num">Blancos</th><th class="num">Nulos</th></tr></thead><tbody>${g.grupos.map((x) => `<tr><td>${esc(x.grupo)}</td><td class="num">${fmt(x.candidatos)}</td><td class="num">${fmt(x.blancos)}</td><td class="num">${fmt(x.nulos)}</td></tr>`).join("") || '<tr><td colspan="4" class="muted">—</td></tr>'}</tbody></table>
      ${g.por_organizacion.length ? `<h2>Resultados por organización / lista</h2>${bars(g.por_organizacion, (r) => r.organizacion, (r) => r.votos)}` : ""}</div></div>
      ${segTable(g, "parroquia", "Por parroquia")}${segTable(g, "genero", "Por mesas de mujeres y de hombres")}</div>`).join("") || "<p class='muted'>Sin dignidades.</p>") + lugaresTable(d) + juntaMatrix(d);
  v.querySelectorAll("[data-acta]").forEach((x) => (x.onclick = () => (location.hash = `#/revision/${x.dataset.acta}`)));
  seg.bind();
};

function lugaresTable(d) {
  const L = d.lugares || [];
  if (!L.length) return "";
  const digs = d.dignidades.map((g) => g.codigo);
  const sinPadron = L.some((x) => x.fuente === "numeracion");
  return `<div class="box"><h2 style="margin-top:0">Juntas por parroquia y zona: cuáles faltan</h2>
    ${sinPadron ? `<p class="small" style="color:var(--amber)">Donde dice «según numeración» no hay padrón: solo se detectan huecos (si llegaron la 1, 2 y 4, falta la 3); las juntas posteriores a la última recibida no se pueden saber. Cargue cuántas juntas tiene cada parroquia en <a href="#/padron">Padrón de juntas</a> para saberlo exactamente.</p>` : ""}
    <div style="overflow-x:auto"><table class="small"><thead><tr><th>Parroquia</th><th>Zona</th><th>Mesas</th><th class="num">Esperadas</th>
      ${digs.map((c) => `<th>${esc(c)}: recibidas · confirmadas</th><th>${esc(c)}: faltan</th>`).join("")}</tr></thead><tbody>
    ${L.map((x) => `<tr><td>${esc(x.parroquia)}</td><td>${esc(x.zona && x.zona !== x.parroquia ? x.zona : "")}</td><td>${{ F: "Mujeres (F)", M: "Hombres (M)" }[x.genero] || esc(x.genero)}</td>
      <td class="num">${x.esperadas ?? '<span class="muted">según numeración</span>'}</td>
      ${digs.map((c) => { const k = x.dignidades[c] || { recibidas: [], confirmadas: 0, faltan: [] };
        return `<td>${k.recibidas.length} · ${k.confirmadas}<div class="muted">${esc(k.recibidas.join(", "))}</div></td><td>${k.faltan.length ? `<b style="color:var(--red)">${esc(k.faltan.join(", "))}</b>` : '<span style="color:var(--green)">ninguna</span>'}</td>`; }).join("")}</tr>`).join("")}
    </tbody></table></div></div>`;
}

function segTable(g, tipo, titulo) {
  const rows = (g.segmentos || []).filter((x) => x.tipo === tipo);
  if (!rows.length || !g.resultados.length) return "";
  const cands = g.resultados.map((r) => [r.clave, r.nombre && r.etiqueta.length > 6 ? r.nombre.replace(/\s*\(lista.*\)/i, "") : `${r.etiqueta} ${r.nombre || ""}`]);
  const name = (v) => (tipo === "genero" ? ({ F: "Mujeres (F)", M: "Hombres (M)" }[v] || v) : v);
  return `<h2>${titulo}</h2><div style="overflow-x:auto"><table class="small"><thead><tr><th>${tipo === "genero" ? "Mesas" : "Parroquia"}</th><th class="num">Actas conf.</th><th class="num">Sufragantes</th>
    ${cands.map(([, n]) => `<th class="num">${esc(n)}</th>`).join("")}<th class="num">Blancos</th><th class="num">Nulos</th></tr></thead><tbody>
    ${rows.map((x) => `<tr><td>${esc(name(x.valor))}</td><td class="num">${fmt(x.actas)}</td><td class="num">${fmt(x.sufragantes)}</td>${cands.map(([k]) => `<td class="num">${fmt(x.candidatos[k] || 0)}</td>`).join("")}<td class="num">${fmt(x.blancos)}</td><td class="num">${fmt(x.nulos)}</td></tr>`).join("")}</tbody></table></div>`;
}

function juntaMatrix(d) {
  const digs = d.dignidades.map((g) => g.codigo);
  if (!d.juntas.length) return "";
  return `<div class="box"><h2 style="margin-top:0">Actas por junta (${d.juntas.length} juntas con actas o en padrón)</h2>
    <table><thead><tr><th>Provincia / Cantón / Parroquia</th><th>Zona</th><th>Junta</th>${digs.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>
    ${d.juntas.map((j) => `<tr><td>${esc(j.provincia)} / ${esc(j.canton)} / ${esc(j.parroquia)}</td><td>${esc(j.zona)}</td><td>${esc(j.junta)} ${esc(j.genero)}</td>
      ${digs.map((c) => { const a = j.actas[c]; return `<td>${a ? `<a href="javascript:void 0" data-acta="${a.id}">${badge(a.estado)}</a>` : '<span class="badge b-error">Falta</span>'}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div>`;
}

// ------------------------------------------------------------------ reportes
routes.reportes = async (v) => {
  const tipos = [["consolidado", "Consolidado general"], ["dignidad", "Resultados por dignidad"], ["candidato", "Resultados por candidato"], ["junta", "Resultados por junta"], ["faltantes", "Actas faltantes"], ["inconsistentes", "Actas inconsistentes"], ["suma", "Actas con inconsistencias (suma y candidatos)"], ["historial", "Historial de correcciones"]];
  const sumas = await api(`/procesos/${pid()}/inconsistencias-suma`);
  const grupos = [["escrita", "Confirmadas con la suma descuadrada (así está escrita el acta)"], ["pendiente", "Por revisar: la suma no cuadra"], ["lectura", "Cuadran: solo la lectura automática estaba mal (corregida)"], ["incompleta", "No se pueden verificar: casillas vacías o valores distintos entre páginas"], ["sin_identificar", "Sin identificar (no se leyó junta o género)"], ["candidatos", "Candidatos no detectados automáticamente (se asignaron, agregaron o descartaron a mano)"]];
  const sumaHtml = `<div class="box"><h2 style="margin-top:0">Actas con inconsistencias</h2>
    <p class="small muted">Suma de votos (candidaturas + blancos + nulos) frente al total de sufragantes, actas que no se pueden comprobar, y actas en las que el sistema no reconoció solo a los candidatos.</p>
    ${sumas.length ? grupos.map(([k, t]) => { const rs = sumas.filter((x) => x.tipo === k);
      if (k === "candidatos" && rs.length) return `<h3 style="margin:10px 0 4px">${t} (${rs.length})</h3>
      <table class="small"><thead><tr><th>Acta</th><th>Parroquia</th><th>Junta</th><th>Código</th><th>Qué no se detectó</th><th>Estado</th></tr></thead><tbody>
      ${rs.map((x) => `<tr class="click" data-acta="${x.acta_id}"><td>#${x.acta_id} ${esc(x.dignidad)}</td><td>${esc(x.parroquia || "")}</td><td>${esc(x.junta || "")} ${esc(x.genero || "")}</td><td>${esc(x.codigo || "")}</td><td style="white-space:normal">${esc(x.detalle)}</td><td>${badge(x.estado)}</td></tr>`).join("")}</tbody></table>`;
      return rs.length ? `<h3 style="margin:10px 0 4px">${t} (${rs.length})</h3>
      <table class="small"><thead><tr><th>Acta</th><th>Parroquia</th><th>Junta</th><th>Código</th><th class="num">Total sufragantes</th><th class="num">Suma votos</th><th>Diferencia</th><th>${k === "lectura" ? "Casillas corregidas" : "Observación"}</th><th>Estado</th></tr></thead><tbody>
      ${rs.map((x) => `<tr class="click" data-acta="${x.acta_id}"><td>#${x.acta_id} ${esc(x.dignidad)}</td><td>${esc(x.parroquia || "")}${x.zona && x.zona !== x.parroquia ? " · " + esc(x.zona) : ""}</td><td>${esc(x.junta || "")} ${esc(x.genero || "")}</td><td>${esc(x.codigo || "")}</td>
        <td class="num">${fmt(x.total_sufragantes)}</td><td class="num">${fmt(x.suma_votos)}</td><td>${esc(x.detalle)}</td><td>${esc(k === "lectura" ? x.correcciones : x.observacion || "")}</td><td>${badge(x.estado)}</td></tr>`).join("")}</tbody></table>` : ""; }).join("")
      : '<p class="muted">Ninguna: todas las actas identificadas cuadran.</p>'}
    <div style="margin-top:8px"><a href="/api/procesos/${pid()}/reportes/suma"><button>Descargar en Excel</button></a></div></div>`;
  v.innerHTML = `<h1>Reportes</h1><p class="hint">Exportación a Excel (.xlsx). Los resultados solo incluyen actas confirmadas.</p>
    <div class="box small" style="padding:8px 10px">Proceso: <b>${esc(state.proceso?.nombre || "")}</b> — los reportes son de este proceso. Para otro, cámbielo en «Proceso electoral» (arriba a la izquierda).</div>
    <div class="box" style="max-width:760px"><h2 style="margin-top:0">Compartir el avance con compañeros</h2>
      <p class="small">Genera <b>un solo archivo</b> (HTML) con el avance por dignidad, los resultados y la tabla de actas por junta. Es de solo lectura, incluye únicamente actas confirmadas y se abre en cualquier celular o computadora sin instalar nada.
      Súbalo a Google Drive / OneDrive o envíelo por WhatsApp o correo. Para actualizar, vuelva a exportarlo (el nombre lleva la fecha y hora del corte).</p>
      <div class="row"><a href="/api/procesos/${pid()}/avance.html"><button class="primary">Exportar avance para compartir</button></a>
      <a href="/api/procesos/${pid()}/avance.html?ver=true" target="_blank"><button>Vista previa</button></a></div></div>
    <table style="max-width:600px">${tipos.map(([k, t]) => `<tr><td>${t}</td><td><a href="/api/procesos/${pid()}/reportes/${k}"><button>Descargar</button></a></td></tr>`).join("")}</table>${sumaHtml}`;
  v.querySelectorAll("tr[data-acta]").forEach((tr) => (tr.onclick = () => (location.hash = `#/revision/${tr.dataset.acta}`)));
};

// ------------------------------------------------------------------ procesos
routes.procesos = async (v) => {
  const P = state.proceso;
  v.innerHTML = `<h1>Procesos electorales</h1><p class="hint">Cada proceso es independiente (catálogo, padrón, actas y resultados).</p>
    ${P ? `<div class="box"><h2 style="margin-top:0">Configuración del proceso activo</h2><div class="form">
      <label>Nombre</label><input id="cn" value="${esc(P.nombre)}">
      <label>Fecha de elección</label><input id="cf" type="date" value="${esc(P.fecha_eleccion || "")}">
      <label>Mesas (JRV) esperadas</label><input id="cj" type="number" min="0" value="${P.juntas_esperadas ?? ""}" placeholder="total de mesas del territorio">
      <span></span><span class="small muted">Se espera <b>un acta por mesa y por dignidad</b> (cada mesa de hombres y de mujeres es una junta receptora con su propia acta).</span>
      <label>Electores habilitados</label><input id="ce" type="number" min="0" value="${P.electores_habilitados ?? ""}" placeholder="p. ej. 20921 (registro electoral del cantón)">
      <label>Máx. electores por mesa</label><input id="cm" type="number" min="0" value="${P.electores_max_mesa ?? ""}" placeholder="p. ej. 400 (si no hay padrón por mesa)">
      <span></span><div id="calc" class="small"></div>
      <label>Carpeta de entrada</label><input id="cc" value="${esc(P.carpeta_entrada || "")}" placeholder="p. ej. C:\\Users\\yo\\actas-colimes (repositorio donde llegan las actas)">
      <label>git pull automático</label><label class="small"><input type="checkbox" id="cg" ${P.entrada_git_pull ? "checked" : ""}> Actualizar el repositorio (git pull) antes de revisar la carpeta, cada minuto</label>
      <span></span><button class="primary" id="cs">Guardar configuración</button></div></div>
    <div class="box" style="border-color:#fecaca"><h2 style="margin-top:0;color:var(--red)">Empezar de nuevo</h2>
      <p class="small">Si las actas cargadas se leyeron mal, puede quitarlas y volver a cargarlas. Se <b>conserva</b> la configuración: dignidades, candidatos, padrón de juntas, totales y carpeta de entrada.
      Se pide escribir el nombre del proceso para confirmar. Le recomendamos hacer antes un respaldo (Sistema).</p>
      <div class="row" style="flex-wrap:wrap;gap:8px">
        <button id="vr">Volver a leer todas las actas subidas</button>
        <button id="vb">Borrar las actas subidas (para subirlas otra vez)</button>
        <button id="pe" style="color:var(--red)">Eliminar este proceso completo</button></div>
      <p class="small muted" style="margin-bottom:0">«Volver a leer» borra todas las lecturas y revisiones (también las confirmadas) y lee de nuevo los mismos archivos. «Borrar» quita también los archivos; si usa carpeta de entrada, sus archivos se vuelven a cargar solos en el siguiente minuto.</p></div>` : ""}
    <h2>Nuevo proceso</h2><div class="box row"><input id="pn" class="grow" value="Elecciones Seccionales y CPCCS 2027"><input id="pf" type="date"><button id="pc">Crear proceso</button></div>
    <table><thead><tr><th>#</th><th>Nombre</th><th>Fecha</th><th class="num">Mesas</th><th class="num">Electores</th><th>Estado</th><th></th></tr></thead><tbody>${state.procesos.map((p) => `<tr><td>${p.id}</td><td>${esc(p.nombre)}</td><td>${esc(p.fecha_eleccion || "")}</td><td class="num">${fmt(p.juntas_esperadas)}</td><td class="num">${fmt(p.electores_habilitados)}</td><td>${p.activo ? '<span class="badge b-confirmada">Activo</span>' : ""}</td><td>${p.activo ? "" : `<button data-a="${p.id}">Activar</button>`}</td></tr>`).join("")}</tbody></table>`;
  const peligro = (texto, fn) => guard(async () => {
    const c = prompt(texto + `\n\nEsta acción no se puede deshacer. Escriba el nombre del proceso para confirmar:\n${P.nombre}`);
    if (c === null) return;
    await fn(c);
  });
  if (P) {
    $("#vr").onclick = peligro("Se borrarán TODAS las lecturas y revisiones de las actas (incluso las confirmadas) y se volverán a leer los archivos ya subidos.", async (c) => {
      const r = await api(`/procesos/${P.id}/vaciar`, { method: "POST", json: { confirmacion: c, releer: true } });
      toast(`${r.actas_borradas} actas quitadas; ${r.documentos} archivos se vuelven a leer (vea Carga de actas).`); location.hash = "#/carga";
    });
    $("#vb").onclick = peligro("Se borrarán TODAS las actas y los archivos subidos de este proceso (la configuración se conserva).", async (c) => {
      const r = await api(`/procesos/${P.id}/vaciar`, { method: "POST", json: { confirmacion: c, releer: false } });
      toast(`${r.actas_borradas} actas y ${r.documentos} archivos borrados. Ya puede volver a subirlos.`); await loadProcesos(); render();
    });
    $("#pe").onclick = peligro("Se eliminará el proceso COMPLETO: configuración, candidatos, padrón, actas y archivos subidos.", async (c) => {
      await api(`/procesos/${P.id}/eliminar`, { method: "POST", json: { confirmacion: c } });
      toast("Proceso eliminado"); await loadProcesos(); render();
    });
  }
  const calc = () => {
    const m = Number($("#cj")?.value || 0), e = Number($("#ce")?.value || 0), mx = Number($("#cm")?.value || 0);
    if (!$("#calc")) return;
    if (!m || !e) { $("#calc").textContent = ""; return; }
    const prom = e / m; const ok = prom >= 150 && prom <= 450;
    $("#calc").innerHTML = `${fmt(e)} electores ÷ ${fmt(m)} mesas = <b>${prom.toFixed(0)} electores por mesa</b> en promedio. ` +
      (ok ? '<span style="color:var(--green)">Coherente.</span>' : `<span style="color:var(--red)">⚠ Poco probable (una JRV suele tener entre 150 y 450 electores): revise el número de mesas o de electores.${prom < 150 ? ` Con ${fmt(e)} electores serían unas ${Math.round(e / 350)} mesas.` : ""}</span>`) +
      (mx && mx < prom ? ' <span style="color:var(--red)">El máximo por mesa es menor que el promedio.</span>' : "");
  };
  ["#cj", "#ce", "#cm"].forEach((k) => $(k) && ($(k).oninput = calc)); calc();
  $("#cs") && ($("#cs").onclick = guard(async () => {
    const num = (k) => ($(k).value ? Number($(k).value) : null);
    await api(`/procesos/${P.id}`, { method: "PUT", json: { nombre: $("#cn").value, descripcion: P.descripcion, fecha_eleccion: $("#cf").value || null, juntas_esperadas: num("#cj"), electores_habilitados: num("#ce"), electores_max_mesa: num("#cm"), carpeta_entrada: $("#cc").value.trim() || null, entrada_git_pull: $("#cg").checked } });
    await loadProcesos(); toast("Configuración guardada: los indicadores se recalculan"); render();
  }));
  $("#pc").onclick = guard(async () => { await api("/procesos", { method: "POST", json: { nombre: $("#pn").value, fecha_eleccion: $("#pf").value || null } }); await loadProcesos(); render(); toast("Proceso creado"); });
  v.querySelectorAll("[data-a]").forEach((b) => (b.onclick = guard(async () => { await api(`/procesos/${b.dataset.a}/activar`, { method: "POST" }); await loadProcesos(); render(); })));
};

// ------------------------------------------------------------------ dignidades y reglas
routes.dignidades = async (v) => {
  const [digs, tpl] = await Promise.all([api(`/procesos/${pid()}/dignidades`), api("/plantillas")]);
  v.innerHTML = `<h1>Dignidades y reglas de validación</h1><p class="hint">Configure cada dignidad y sus grupos. Las reglas deben revisarse y <b>verificarse</b> antes de permitir la confirmación definitiva de actas. No se aplica la fórmula unipersonal a elecciones pluripersonales.</p>
    <div id="dl"></div><h2>Nueva dignidad</h2><div class="box form"><label>Código</label><input id="nc" placeholder="CONCEJAL_URBANO"><label>Nombre</label><input id="nn"><label>Tipo</label><select id="nt"><option>unipersonal</option><option>pluripersonal</option></select>
    <label>Plantilla</label><select id="np"><option value="">(sin plantilla aún)</option>${tpl.plantillas.map((t) => `<option>${esc(t.id)}</option>`).join("")}</select><span></span><button id="nb">Agregar</button></div>`;
  $("#dl").innerHTML = digs.map((d) => `<div class="box" data-d="${d.id}"><div class="row"><h2 style="margin:0">${esc(d.nombre)}</h2><span class="badge">${esc(d.codigo)}</span><span class="badge">${esc(d.tipo)}</span>
      ${d.reglas_verificadas ? `<span class="badge b-confirmada">Reglas verificadas por ${esc(d.reglas_verificadas_por)}</span>` : '<span class="badge b-requiere_revision">Reglas sin verificar</span>'}</div>
    <div class="form" style="margin-top:8px"><label>Nombre</label><input data-f="nombre" value="${esc(d.nombre)}"><label>Tipo</label><select data-f="tipo">${["unipersonal", "pluripersonal"].map((t) => `<option ${t === d.tipo ? "selected" : ""}>${t}</option>`).join("")}</select>
      <label>Plantilla</label><select data-f="plantilla_id"><option value=""></option>${tpl.plantillas.map((t) => `<option ${t.id === d.plantilla_id ? "selected" : ""}>${esc(t.id)}</option>`).join("")}</select>
      <label>Ámbito</label><select data-f="ambito">${["nacional", "provincia", "canton", "circunscripcion", "parroquia"].map((t) => `<option ${t === d.ambito ? "selected" : ""}>${t}</option>`).join("")}</select>
      <label>Páginas por acta</label><input data-f="paginas_por_acta" type="number" min="1" value="${d.paginas_por_acta ?? ""}" placeholder="si el acta no indica PÁGINA X DE Y">
      <label>Actas esperadas</label><input data-f="actas_esperadas" type="number" min="0" value="${d.actas_esperadas ?? ""}" placeholder="vacío = una por junta (total del proceso)">
      <label>Grupos</label><div>${d.grupos.map((g) => `<div class="row" data-g><input data-gk="codigo" value="${esc(g.codigo)}" style="width:80px"><input data-gk="nombre" value="${esc(g.nombre)}" class="grow"><input data-gk="votos_por_elector" type="number" value="${g.votos_por_elector ?? ""}" placeholder="votos/elector" style="width:110px"><input data-gk="escanos" type="number" value="${g.escanos ?? ""}" placeholder="escaños" style="width:80px"><label class="small"><input type="checkbox" data-gk="ignorar" ${g.ignorar ? "checked" : ""}> ignorar</label></div>`).join("")}<button class="small" data-addg>+ grupo</button></div></div>
    <h2>Reglas (plantilla ${esc(d.plantilla_id || "—")})</h2><table><thead><tr><th>Activa</th><th>Regla</th><th>Tipo</th><th>Severidad</th><th>Factor</th></tr></thead><tbody>${d.reglas.map((r) => `<tr data-r="${esc(r.id)}"><td><input type="checkbox" data-rk="enabled" ${r.enabled ? "checked" : ""}></td><td>${esc(r.description)}<div class="small muted mono">${esc(r.id)} · ${esc((r.terms || []).join(" + "))}${r.target ? " vs " + esc(r.target) : ""}</div></td><td>${esc(r.type)}</td>
      <td><select data-rk="severity">${["error", "warning"].map((s) => `<option ${s === r.severity ? "selected" : ""}>${s}</option>`).join("")}</select></td><td>${["sum_le", "votos_multiples"].includes(r.type) ? `<input data-rk="factor" type="number" step="1" min="0" value="${r.factor}" style="width:70px">` : ""}</td></tr>`).join("")}</tbody></table>
    <div class="row" style="margin-top:8px"><button data-save>Guardar cambios</button>${d.reglas_verificadas ? '<button data-unv>Quitar verificación</button>' : '<button class="primary" data-ver>He revisado las reglas: verificar</button>'}<span class="small muted">Guardar cambios en reglas quita la verificación.</span></div></div>`).join("");
  v.querySelectorAll("[data-d]").forEach((box) => {
    const id = box.dataset.d; const d = digs.find((x) => String(x.id) === id);
    box.querySelector("[data-addg]").onclick = (e) => { e.preventDefault(); e.target.insertAdjacentHTML("beforebegin", `<div class="row" data-g><input data-gk="codigo" style="width:80px"><input data-gk="nombre" class="grow"><input data-gk="votos_por_elector" type="number" placeholder="votos/elector" style="width:110px"><input data-gk="escanos" type="number" placeholder="escaños" style="width:80px"></div>`); };
    box.querySelector("[data-save]").onclick = guard(async () => {
      const f = (k) => box.querySelector(`[data-f="${k}"]`).value;
      const reglas_config = {};
      box.querySelectorAll("tr[data-r]").forEach((tr) => { const o = { enabled: tr.querySelector('[data-rk="enabled"]').checked, severity: tr.querySelector('[data-rk="severity"]').value }; const fa = tr.querySelector('[data-rk="factor"]'); if (fa) o.factor = Number(fa.value); reglas_config[tr.dataset.r] = o; });
      const grupos = [...box.querySelectorAll("[data-g]")].map((g) => { const o = {}; g.querySelectorAll("[data-gk]").forEach((i) => (o[i.dataset.gk] = i.type === "checkbox" ? i.checked : i.type === "number" ? (i.value === "" ? null : Number(i.value)) : i.value.trim())); return o; }).filter((g) => g.codigo);
      await api(`/dignidades/${id}`, { method: "PUT", json: { codigo: d.codigo, nombre: f("nombre"), tipo: f("tipo"), plantilla_id: f("plantilla_id") || null, ambito: f("ambito"), paginas_por_acta: f("paginas_por_acta") ? Number(f("paginas_por_acta")) : null, actas_esperadas: f("actas_esperadas") ? Number(f("actas_esperadas")) : null, orden: d.orden, reglas_config, grupos } });
      toast("Guardado"); render();
    });
    const ver = box.querySelector("[data-ver]"), unv = box.querySelector("[data-unv]");
    ver && (ver.onclick = guard(async () => { if (!confirm("¿Confirma que revisó y verificó las reglas de validación de esta dignidad conforme a la normativa vigente?")) return; await api(`/dignidades/${id}/verificar-reglas?verificado=true`, { method: "POST" }); render(); }));
    unv && (unv.onclick = guard(async () => { await api(`/dignidades/${id}/verificar-reglas?verificado=false`, { method: "POST" }); render(); }));
  });
  $("#nb").onclick = guard(async () => { await api(`/procesos/${pid()}/dignidades`, { method: "POST", json: { codigo: $("#nc").value.trim().toUpperCase(), nombre: $("#nn").value.trim(), tipo: $("#nt").value, plantilla_id: $("#np").value || null } }); render(); });
};

// ------------------------------------------------------------------ catálogo
routes.catalogo = async (v) => {
  const [digs, orgs, cands] = await Promise.all([api(`/procesos/${pid()}/dignidades`), api(`/procesos/${pid()}/organizaciones`), api(`/procesos/${pid()}/candidatos`)]);
  const dname = Object.fromEntries(digs.map((d) => [d.id, d.nombre]));
  v.innerHTML = `<h1>Organizaciones y candidatos</h1><p class="hint">La etiqueta es el identificador de la fila en el acta (A, B, C… para alcaldía; M1, H1, P1… para CPCCS). El ámbito territorial evita confundir la lista A de un cantón con la de otro. La cantidad de candidatos no tiene límite.</p>
    <div class="grid2"><div class="box"><h2 style="margin-top:0">Importar candidatos (CSV / Excel)</h2><p class="small muted">Columnas: dignidad, grupo, etiqueta, nombre, organizacion, lista, provincia, canton, circunscripcion, parroquia</p><input type="file" id="ci" accept=".csv,.xlsx"><div id="cim" class="small"></div></div>
    <div class="box"><h2 style="margin-top:0">Nuevo candidato</h2><div class="row"><select id="cd">${digs.map((d) => `<option value="${d.id}">${esc(d.nombre)}</option>`).join("")}</select><input id="cg" placeholder="grupo" value="UNICO" style="width:70px"><input id="ce" placeholder="etiqueta" style="width:70px"><input id="cn" placeholder="nombre" class="grow"></div>
      <div class="row" style="margin-top:6px"><select id="co"><option value="">(organización)</option>${orgs.map((o) => `<option value="${o.id}">${esc(o.nombre)}</option>`).join("")}</select><input id="cp" placeholder="provincia" style="width:110px"><input id="cc" placeholder="cantón" style="width:110px"><button id="cb">Agregar</button></div></div></div>
    <h2>Organizaciones políticas (${orgs.length})</h2><div class="row" style="margin-bottom:6px"><input id="on" placeholder="nombre" class="grow"><input id="os" placeholder="siglas" style="width:90px"><input id="ol" placeholder="lista" style="width:70px"><button id="ob">Agregar</button></div>
    <table><thead><tr><th>Nombre</th><th>Siglas</th><th>Lista</th><th></th></tr></thead><tbody>${orgs.map((o) => `<tr><td>${esc(o.nombre)}</td><td>${esc(o.siglas || "")}</td><td>${esc(o.lista || "")}</td><td><button class="danger small" data-do="${o.id}">Eliminar</button></td></tr>`).join("")}</tbody></table>
    <h2>Candidatos (${cands.length})</h2><table><thead><tr><th>Dignidad</th><th>Grupo</th><th>Etiqueta</th><th>Nombre</th><th>Organización</th><th>Ámbito</th><th></th></tr></thead><tbody>${cands.map((c) => `<tr><td>${esc(dname[c.dignidad_id])}</td><td>${esc(c.grupo_codigo)}</td><td>${esc(c.etiqueta)}</td><td>${esc(c.nombre)}</td><td>${esc(c.organizacion || "")}</td><td class="small">${esc([c.provincia, c.canton, c.circunscripcion, c.parroquia].filter(Boolean).join(" / ") || "nacional")}</td><td><button class="danger small" data-dc="${c.id}">Eliminar</button></td></tr>`).join("")}</tbody></table>`;
  $("#ci").onchange = guard(async (e) => { const fd = new FormData(); fd.append("archivo", e.target.files[0]); const r = await api(`/procesos/${pid()}/candidatos/importar`, { method: "POST", body: fd }); toast(`${r.creados} candidatos importados` + (r.errores.length ? `, ${r.errores.length} filas con error` : "")); render(); });
  $("#cb").onclick = guard(async () => { await api(`/procesos/${pid()}/candidatos`, { method: "POST", json: { dignidad_id: Number($("#cd").value), grupo_codigo: $("#cg").value || "UNICO", etiqueta: $("#ce").value, nombre: $("#cn").value, organizacion_id: $("#co").value ? Number($("#co").value) : null, provincia: $("#cp").value || null, canton: $("#cc").value || null } }); render(); });
  $("#ob").onclick = guard(async () => { await api(`/procesos/${pid()}/organizaciones`, { method: "POST", json: { nombre: $("#on").value, siglas: $("#os").value || null, lista: $("#ol").value || null } }); render(); });
  v.querySelectorAll("[data-do]").forEach((b) => (b.onclick = guard(async () => { await api(`/organizaciones/${b.dataset.do}`, { method: "DELETE" }); render(); })));
  v.querySelectorAll("[data-dc]").forEach((b) => (b.onclick = guard(async () => { await api(`/candidatos/${b.dataset.dc}`, { method: "DELETE" }); render(); })));
};

// ------------------------------------------------------------------ padrón
routes.padron = async (v) => {
  v.innerHTML = `<h1>Padrón de juntas</h1><p class="hint">Permite calcular actas esperadas, faltantes y avance real, y validar sufragantes contra electores habilitados.</p>
    <div class="box"><b>Importar CSV o Excel</b> <span class="small muted">— columnas: provincia, canton, circunscripcion, parroquia, zona, junta, genero (F/M), electores, dignidades (p. ej. <span class="mono">ALCALDE;CPCCS</span>)</span>
    <div class="row" style="margin-top:6px"><input type="file" id="pi" accept=".csv,.xlsx"><span id="pim" class="small"></span><span class="grow"></span><button class="danger" id="pv">Vaciar padrón</button></div></div>
    <div class="box"><b>Juntas esperadas por parroquia</b> <span class="small muted">— si no tiene el padrón detallado: indique cuántas juntas de mujeres y de hombres tiene cada parroquia (o zona) y se crean numeradas desde 1. Así el sistema sabe exactamente cuáles faltan.</span>
      <div class="row" style="margin-top:6px;flex-wrap:wrap;gap:6px">
        <input id="gp" placeholder="Parroquia (p. ej. SAN JACINTO)" style="width:220px"><input id="gz" placeholder="Zona (opcional; igual a la parroquia)" style="width:220px">
        <label class="small">Mujeres (F) <input id="gf" type="number" min="0" style="width:70px"></label><label class="small">Hombres (M) <input id="gm" type="number" min="0" style="width:70px"></label>
        <label class="small"><input type="checkbox" id="gda" checked> Alcalde</label><label class="small"><input type="checkbox" id="gdc" checked> Concejales</label>
        <button class="primary" id="gb">Crear juntas</button><span id="gmsg" class="small"></span></div>
      <div class="small muted" style="margin-top:4px">Escriba la parroquia y la zona tal como salen en el encabezado del acta (PARROQUIA: … / ZONA: …).</div></div>
    <div class="row" style="margin-bottom:6px"><input id="pq" placeholder="Buscar" class="grow"><span id="pt" class="small muted"></span></div>
    <table><thead><tr><th>Provincia</th><th>Cantón</th><th>Circunscripción</th><th>Parroquia</th><th>Zona</th><th>Junta</th><th>Género</th><th class="num">Electores</th><th>Dignidades</th></tr></thead><tbody id="ptb"></tbody></table>`;
  const draw = async () => {
    const d = await api(`/procesos/${pid()}/juntas?q=${encodeURIComponent($("#pq").value)}`);
    $("#pt").textContent = `${fmt(d.total)} juntas · ${fmt(d.electores)} electores habilitados (mostrando ${d.items.length})`;
    $("#ptb").innerHTML = d.items.map((j) => `<tr><td>${esc(j.provincia)}</td><td>${esc(j.canton)}</td><td>${esc(j.circunscripcion || "")}</td><td>${esc(j.parroquia)}</td><td>${esc(j.zona)}</td><td>${esc(j.numero)}</td><td>${esc(j.genero)}</td><td class="num">${fmt(j.electores)}</td><td class="small">${esc((j.dignidades_esperadas || []).join(", "))}</td></tr>`).join("");
  };
  $("#pi").onchange = guard(async (e) => { const fd = new FormData(); fd.append("archivo", e.target.files[0]); const r = await api(`/procesos/${pid()}/juntas/importar`, { method: "POST", body: fd }); $("#pim").textContent = `${r.creadas} creadas, ${r.actualizadas} actualizadas, ${r.errores.length} filas con error`; draw(); });
  $("#gb").onclick = guard(async () => {
    const dig = [$("#gda").checked && "ALCALDE", $("#gdc").checked && "CONCEJALES"].filter(Boolean);
    const par = $("#gp").value.trim().toUpperCase();
    const r = await api(`/procesos/${pid()}/juntas/generar`, { method: "POST", json: { parroquia: par, zona: $("#gz").value.trim().toUpperCase() || par, femeninas: Number($("#gf").value || 0), masculinas: Number($("#gm").value || 0), dignidades: dig } });
    $("#gmsg").textContent = `${r.creadas} juntas creadas${r.actualizadas ? `, ${r.actualizadas} ya existían` : ""}.`; draw();
  });
  $("#pv").onclick = guard(async () => { if (!confirm("¿Eliminar todas las juntas del padrón de este proceso?")) return; await api(`/procesos/${pid()}/juntas`, { method: "DELETE" }); draw(); });
  let t; $("#pq").oninput = () => { clearTimeout(t); t = setTimeout(guard(draw), 300); };
  await draw();
};

// ------------------------------------------------------------------ plantillas
routes.plantillas = async (v) => {
  const d = await api("/plantillas");
  v.innerHTML = `<h1>Plantillas de actas</h1><p class="hint">Las plantillas son archivos JSON en <span class="mono">backend/templates/</span>. Para incorporar un nuevo formato (concejales, prefectos, vocales) copie una plantilla, ajuste anclas, regiones de referencia, grupos y reglas, y recargue esta página: no se modifica el motor OCR.</p>
    ${Object.keys(d.errores).length ? `<div class="box" style="color:var(--red)">Plantillas con errores: ${esc(JSON.stringify(d.errores))}</div>` : ""}
    ${d.plantillas.map((t) => `<div class="box"><div class="row"><h2 style="margin:0">${esc(t.dignidad_nombre)}</h2><span class="badge">${esc(t.id)} v${esc(t.version)}</span><span class="badge">${esc(t.tipo_eleccion)}</span></div>
      <p class="small muted">Grupos: ${t.groups.map((g) => `${esc(g.code)} (${esc(g.name)}, etiquetas ${esc(g.candidates.label_regex)})`).join(" · ")} · Identificación: ${t.identification.map((i) => esc(i.key)).join(", ")} · Reglas: ${t.rules.length}</p>
      <details><summary class="small">Ver JSON</summary><pre class="small mono" style="max-height:400px;overflow:auto">${esc(JSON.stringify(t, null, 2))}</pre></details></div>`).join("")}`;
};

// ------------------------------------------------------------------ sistema
routes.sistema = async (v) => {
  const s = await api("/sistema");
  v.innerHTML = `<h1>Sistema y respaldo</h1>
    <div class="box"><h2 style="margin-top:0">Motores locales</h2><table>
      <tr><td>Motor OCR (texto impreso)</td><td>${esc(s.motor_ocr || "no instalado")}</td></tr>
      <tr><td>Modelo de dígitos</td><td class="small mono">${esc(s.modelo_digitos.modelo)} · ${esc(s.modelo_digitos.entrenamiento)} · exactitud MNIST ${esc(s.modelo_digitos.exactitud_test_mnist)}<br>${esc(s.modelo_digitos.estado_validacion)}</td></tr>
      <tr><td>Carpeta de datos</td><td class="mono small">${esc(s.datos)}</td></tr><tr><td>Plantillas</td><td>${esc(s.plantillas.join(", "))}</td></tr></table></div>
    <div class="box"><h2 style="margin-top:0">Respaldo</h2><p class="small muted">Genera un ZIP con la base de datos, los documentos originales, las imágenes procesadas y las plantillas. Se guarda también en <span class="mono">data/respaldos</span>.</p><button class="primary" id="bk">Crear y descargar respaldo</button></div>
    <div class="box"><h2 style="margin-top:0">Restaurar</h2><p class="small muted">Reemplaza todos los datos actuales por los del respaldo (antes se crea un respaldo automático del estado actual).</p><div class="row"><input type="file" id="rf" accept=".zip"><input id="rc" placeholder="Escriba RESTAURAR"><button class="danger" id="rb">Restaurar</button></div></div>`;
  $("#bk").onclick = guard(async () => { const r = await api("/sistema/respaldo", { method: "POST" }); const b = await r.blob(); const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = (r.headers.get("content-disposition") || "").split("filename=")[1]?.replace(/"/g, "") || "respaldo.zip"; a.click(); });
  $("#rb").onclick = guard(async () => { const fd = new FormData(); fd.append("archivo", $("#rf").files[0]); fd.append("confirmar", $("#rc").value); const r = await api("/sistema/restaurar", { method: "POST", body: fd }); toast(r.mensaje); setTimeout(() => location.reload(), 1500); });
};

// ------------------------------------------------------------------ inicio
(async () => { try { await loadProcesos(); } catch (e) { toast("No se pudo conectar con el servidor: " + e.message, true); } render(); })();
