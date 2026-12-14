/* Interfaz de la práctica: dibuja la topología con Cytoscape.js y la
   actualiza cada 2 s leyendo /api/estado. */
'use strict';

const COLOR = { arriba: '#1f9d55', abajo: '#d64545', 'sin-datos': '#9aa3ad' };
let cy = null;
let firma = '';          // ids de los elementos dibujados (si cambian, se redibuja)
let refresco = 2000;

function estilo() {
  const porEstado = (sel, prop) => Object.entries(COLOR).map(([e, c]) =>
    ({ selector: `${sel}.${e}`, style: { [prop]: c } }));
  return [
    { selector: 'node', style: {
        label: 'data(label)', 'text-wrap': 'wrap', 'font-size': 11, 'text-valign': 'bottom',
        'text-margin-y': 4, color: '#1d2430', 'background-color': '#fff',
        'border-width': 3, width: 34, height: 34 } },
    { selector: 'node.host', style: { shape: 'round-rectangle', width: 40, height: 28 } },
    { selector: 'node.web', style: { shape: 'round-tag', width: 40, height: 34 } },
    { selector: 'node.switch', style: { shape: 'rectangle', width: 46, height: 22 } },
    { selector: 'node.router', style: { shape: 'ellipse', width: 42, height: 42 } },
    ...porEstado('node', 'border-color'),
    { selector: 'node.abajo', style: { 'background-color': '#fbe0e0' } },
    { selector: 'node.sede', style: {
        'background-color': '#f3f6fa', 'border-width': 1, 'border-color': '#c8d0da',
        label: 'data(label)', 'text-valign': 'top', 'text-halign': 'center',
        'font-size': 14, 'font-weight': 600, padding: 24, shape: 'round-rectangle' } },
    { selector: 'edge', style: {
        width: 3, 'curve-style': 'straight', label: 'data(label)', 'font-size': 11,
        'text-background-color': '#fff', 'text-background-opacity': 0.9,
        'text-background-padding': 2, 'text-rotation': 'none' } },
    ...porEstado('edge', 'line-color'),
    { selector: 'edge.wan', style: { width: 5, 'text-margin-y': -14 } },
    { selector: 'edge.tunel', style: { width: 6, 'line-style': 'dashed', 'text-margin-y': -16 } },
    { selector: 'edge.abajo', style: { 'line-style': 'solid', width: 6 } },
    { selector: 'edge.sin-datos', style: { 'line-style': 'dashed' } },
  ];
}

function dibujar(elementos) {
  const nuevaFirma = elementos.map(e => e.data.id).sort().join(',');
  if (!cy) {
    cy = cytoscape({ container: document.getElementById('grafo'), elements: elementos,
                     style: estilo(), layout: { name: 'preset', fit: true, padding: 40 },
                     wheelSensitivity: 0.2, autoungrabify: true });
    firma = nuevaFirma;
    window.addEventListener('resize', () => { cy.resize(); cy.fit(undefined, 40); });
    cy.on('tap', 'node', ev => elegirOrigen(ev.target.id()));
    cy.on('cxttap', 'node', ev => elegirDestino(ev.target.id()));
    return;
  }
  if (nuevaFirma !== firma) {            // cambió el modo (demo <-> distribuido)
    cy.elements().remove();
    cy.add(elementos);
    cy.layout({ name: 'preset', fit: true, padding: 40 }).run();
    firma = nuevaFirma;
    return;
  }
  for (const e of elementos) {           // solo actualizar estado y etiquetas
    const el = cy.getElementById(e.data.id);
    el.data(e.data);
    el.classes(e.classes || '');
  }
}

const fmtBps = v => v == null ? '—' :
  v >= 1e6 ? `${(v / 1e6).toFixed(1)} Mbit/s` : v >= 1e3 ? `${(v / 1e3).toFixed(1)} kbit/s` : `${v.toFixed(0)} bit/s`;

function fila(k, v) { return `<tr><td>${k}</td><td class="num">${v}</td></tr>`; }

function tarjeta(sede, info, modo) {
  const r = info.reporte || {};
  const conectada = info.conectada;
  const estado = conectada ? '<span class="pastilla arriba">conectada</span>'
                           : '<span class="pastilla abajo">desconectada</span>';
  let html = `<h3>${info.titulo} ${estado}</h3><table>`;
  html += fila('LAN', info.lan);
  html += fila('Último reporte', info.ultimo_reporte
    ? `${info.ultimo_reporte} (hace ${info.edad_s} s)` : 'nunca');
  if (info.reporte) {
    html += fila('RTT r-rio ↔ r-uio', r.rtt_ms != null ? `${r.rtt_ms.toFixed(1)} ms` : 'sin respuesta');
    html += fila('WAN salida / entrada', `${fmtBps(r.wan && r.wan.tx_bps)} / ${fmtBps(r.wan && r.wan.rx_bps)}`);
    if (modo !== 'demo') {
      const vx = r.vxlan || {};
      const ok = vx.existe && vx.link_state === 'up';
      html += fila('Puerto vx0', `<span class="punto ${ok ? 'arriba' : 'abajo'}"></span> ` +
        (vx.existe ? `${vx.link_state}${vx.error ? ' · ' + vx.error : ''}` : 'no existe'));
      html += fila('Peer (otra PC)', r.peer || '—');
    }
    html += fila('MTU Mininet', r.mtu || '—');
    html += fila('PC de la sede', r.pc || info.origen || '—');
  }
  html += '</table>';
  if (conectada) {
    html += `<div class="botones-wan">
      <button type="button" class="peligro" data-wan="${sede}" data-enlace="down">Cortar WAN</button>
      <button type="button" data-wan="${sede}" data-enlace="up">Restablecer WAN</button></div>`;
  }
  return html;
}

async function actualizar() {
  try {
    const resp = await fetch('/api/estado', { cache: 'no-store' });
    const d = await resp.json();
    refresco = (d.refresco_s || 2) * 1000;
    dibujar(d.grafo);
    document.getElementById('modo').textContent =
      `modo: ${d.modo === 'demo' ? 'demo (una PC)' : d.modo === 'distribuido' ? 'dos PCs (VXLAN)' : d.modo}`;
    const w = document.getElementById('wan-global');
    const txt = { arriba: 'WAN arriba', caido: 'WAN CAÍDO', desconocido: 'WAN sin datos' }[d.resumen.wan];
    w.textContent = txt + (d.resumen.rtt_ms != null ? ` · RTT ${d.resumen.rtt_ms} ms` : '');
    w.className = `pastilla ${d.resumen.wan}`;
    document.getElementById('actualizado').textContent = `actualizado ${d.generado}`;
    for (const s of ['riobamba', 'quito']) {
      document.getElementById(`tarjeta-${s}`).innerHTML = tarjeta(s, d.sedes[s], d.modo);
    }
    const alertas = [];
    for (const s of ['riobamba', 'quito']) {
      const info = d.sedes[s];
      if (!info.conectada) {
        const nombre = info.titulo.charAt(0) + info.titulo.slice(1).toLowerCase();
        alertas.push(`${nombre} desconectada` + (info.ultimo_reporte
          ? ` — último reporte ${info.ultimo_reporte}` : ' — todavía no ha reportado'));
      }
    }
    if (d.resumen.wan === 'caido') alertas.push('Enlace WAN caído');
    document.getElementById('alertas').innerHTML = alertas.map(a => `<div>${a}</div>`).join('');
  } catch (e) {
    document.getElementById('actualizado').textContent = `sin conexión con el servidor (${e.message})`;
  } finally {
    setTimeout(actualizar, refresco);
  }
}

// ---------------------------------------------------------------------
// Pruebas: la página pide, la sede del origen ejecuta (lib/acciones.py)
// ---------------------------------------------------------------------
const $ = id => document.getElementById(id);
let NODOS = null;          // respuesta de /api/nodos
let destinoAuto = true;    // el destino lo puso la página (se puede reemplazar)

function sedeDe(nombre) {
  for (const [sede, info] of Object.entries(NODOS.sedes)) {
    if (info.nodos.some(n => n.nombre === nombre)) return sede;
  }
  return null;
}
const otra = sede => sede === 'riobamba' ? 'quito' : 'riobamba';

function destinoSugerido() {
  const tipo = $('p-tipo').value;
  const remota = NODOS.sedes[otra(sedeDe($('p-origen').value) || 'riobamba')];
  if (tipo === 'http') return NODOS.dominio;
  if (tipo === 'iperf') return remota.iperf;
  return remota.nodos.find(n => n.tipo === 'host').nombre;
}

function ponerDestino(valor, auto) {
  $('p-destino').value = valor;
  destinoAuto = auto;
}

function cambioTipo() {
  const tipo = $('p-tipo').value;
  document.querySelectorAll('#form-prueba .opciones').forEach(el => {
    el.hidden = el.dataset.tipo !== tipo;
  });
  if (destinoAuto) ponerDestino(destinoSugerido(), true);
}

function elegirOrigen(nombre) {
  if (!NODOS || !sedeDe(nombre)) return;
  $('p-origen').value = nombre;
  if (destinoAuto) ponerDestino(destinoSugerido(), true);
}

function elegirDestino(nombre) {
  if (!NODOS || !sedeDe(nombre)) return;
  ponerDestino(nombre, false);
}

async function cargarNodos() {
  try {
    NODOS = await (await fetch('/api/nodos', { cache: 'no-store' })).json();
  } catch (e) {
    setTimeout(cargarNodos, 2000);
    return;
  }
  const origen = $('p-origen'), lista = $('p-destinos');
  origen.innerHTML = '';
  lista.innerHTML = '';
  for (const info of ['riobamba', 'quito'].map(s => NODOS.sedes[s])) {
    const grupo = document.createElement('optgroup');
    grupo.label = info.titulo;
    for (const n of info.nodos) {
      grupo.append(new Option(`${n.nombre} (${n.ip})`, n.nombre));
      lista.append(new Option(`${n.ip} · ${info.titulo}`, n.nombre));
      if (n.ip_wan) lista.append(new Option(`${n.nombre} WAN · ${info.titulo}`, n.ip_wan));
    }
    origen.append(grupo);
  }
  lista.append(new Option('srv-web por dominio', NODOS.dominio));
  $('p-servidores').textContent = 'Servidores iperf3: ' + ['riobamba', 'quito'].map(s => {
    const n = NODOS.sedes[s].nodos.find(x => x.nombre === NODOS.sedes[s].iperf);
    return n ? `${n.nombre} (${n.ip})` : NODOS.sedes[s].iperf;
  }).join(', ');
  cambioTipo();
}

function mostrarError(msg) {
  $('p-error').textContent = msg || '';
}

const ETIQUETA = { pendiente: 'esperando a la sede…', 'en-curso': 'en curso…',
                   terminado: 'listo', error: 'error' };

function entradaConsola(a) {
  let el = document.getElementById(`accion-${a.id}`);
  if (!el) {
    el = document.createElement('div');
    el.className = 'entrada';
    el.id = `accion-${a.id}`;
    el.innerHTML = '<div class="cab"><span class="desc"></span><span class="pastilla"></span>' +
                   '<span class="hora tenue"></span></div><pre></pre>';
    $('consola').prepend(el);
    while ($('consola').children.length > 8) $('consola').lastElementChild.remove();
  }
  el.querySelector('.desc').textContent = a.descripcion;
  const p = el.querySelector('.pastilla');
  p.textContent = ETIQUETA[a.estado] || a.estado;
  p.className = 'pastilla ' + ({ terminado: 'arriba', error: 'abajo' }[a.estado] || 'sin-datos');
  el.querySelector('.hora').textContent =
    new Date(a.creado * 1000).toLocaleTimeString('es-EC', { hour12: false });
  const pre = el.querySelector('pre');
  const abajo = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4;
  pre.textContent = a.salida || '';
  if (abajo) pre.scrollTop = pre.scrollHeight;
}

async function seguir(id) {
  try {
    const a = await (await fetch(`/api/acciones/${id}`, { cache: 'no-store' })).json();
    if (a.error) return;
    entradaConsola(a);
    if (a.estado === 'pendiente' || a.estado === 'en-curso') setTimeout(() => seguir(id), 600);
  } catch (e) {
    setTimeout(() => seguir(id), 1500);
  }
}

async function lanzar(orden) {
  mostrarError('');
  try {
    const resp = await fetch('/api/acciones', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(orden) });
    const a = await resp.json();
    if (!resp.ok) { mostrarError(a.error || `error ${resp.status}`); return; }
    entradaConsola(a);
    seguir(a.id);
  } catch (e) {
    mostrarError(`sin conexión con el servidor (${e.message})`);
  }
}

$('form-prueba').addEventListener('submit', ev => {
  ev.preventDefault();
  const tipo = $('p-tipo').value;
  const orden = { tipo, origen: $('p-origen').value, destino: $('p-destino').value.trim() };
  if (tipo === 'ping') {
    orden.cantidad = $('p-cantidad').value;
    orden.tamano = $('p-tamano').value;
    orden.df = $('p-df').checked;
  } else if (tipo === 'iperf') {
    orden.segundos = $('p-segundos').value;
  }
  lanzar(orden);
});
$('p-tipo').addEventListener('change', cambioTipo);
$('p-origen').addEventListener('change', () => elegirOrigen($('p-origen').value));
$('p-destino').addEventListener('input', () => { destinoAuto = $('p-destino').value === ''; });
document.querySelector('aside').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-wan]');
  if (b) lanzar({ tipo: 'wan', sede: b.dataset.wan, enlace: b.dataset.enlace });
});

cargarNodos();
actualizar();
