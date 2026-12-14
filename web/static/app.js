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
  return html + '</table>';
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

actualizar();
