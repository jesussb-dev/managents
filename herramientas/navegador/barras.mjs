// Las barras de desplazamiento: la de la cabecera (proyectos y sesiones abiertas), que sale si no caben, no mueve nada y
// se arrastra con el ratón; y el estilo de las demás. Código 1 si algo va mal.
//
// Uso: node barras.mjs <carpeta>   (solo hace falta Chrome: arranca y para él su ManAgents, ver LEEME.md)
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { conectar } from './cdp.mjs';

if (!process.argv[2]) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const P = mkdtempSync(join(process.argv[2], 'barras-'));
const AQUI = dirname(fileURLToPath(import.meta.url));
const exigir = (bien, texto) => { console.log(`${bien ? '·' : '✗'} ${texto}`); if (!bien) process.exitCode = 1; };

const NOMBRES = ['Mareógrafo', 'Brújula', 'Almanaque', 'Sextante', 'Bitácora de a bordo', 'Astrolabio', 'Cuaderno', 'Velero', 'Compás', 'Horizonte', 'Puerto', 'Marea alta'];
NOMBRES.forEach((nombre) => mkdirSync(join(P, 'datos/Projects', nombre), { recursive: true }));
const proceso = spawn('python3', [join(AQUI, 'lanzar.py'), 'falso', '0', join(P, 'datos')]);
process.on('exit', () => proceso.kill());
const direccion = await new Promise((resolver, rechazar) => {
  let dicho = '';
  const leer = (trozo) => { dicho += trozo; const hay = dicho.match(/http:\/\/\S+#t=[\w-]+/); if (hay) resolver(hay[0]); };
  proceso.stdout.on('data', leer);
  proceso.stderr.on('data', leer);
  proceso.on('exit', () => rechazar(new Error(`ManAgents no arrancó: ${dicho}`)));
});
const [sitio, llave] = direccion.split('#t=');
const abrir = () => fetch(`${sitio}api/sesion`, {
  method: 'POST', headers: { 'X-ManAgents-Token': llave, 'Content-Type': 'application/json' }, body: JSON.stringify({ proyecto: 'ManAgents' }),
}).then((r) => { if (!r.ok) throw new Error(`No se abrió la sesión: ${r.status}`); });

const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.enviar('Emulation.setScrollbarsHidden', { hidden: false });
const raton = (type, x, y, buttons = 0) => c.enviar('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' && !buttons ? 'none' : 'left', buttons, clickCount: 1 });
const arrastrar = async (de, a, y) => {
  await raton('mouseMoved', de, y);
  await raton('mousePressed', de, y, 1);
  for (let i = 1; i <= 8; i += 1) await raton('mouseMoved', de + ((a - de) * i) / 8, y + i * 10, 1);
  await c.dormir(50);
};
const mirar = (nav) => c.evaluar(`(() => {
  const nav = document.getElementById('${nav}'), carril = document.querySelector('[data-carril="${nav}"]'), cab = document.querySelector('header');
  const r = (x) => { const b = x.getBoundingClientRect(); return { x: b.x, y: b.y, ancho: b.width, alto: b.height, abajo: b.bottom }; };
  const fichas = [...nav.children].map((x) => x.getBoundingClientRect());
  return { cabe: nav.scrollWidth <= nav.clientWidth + 1, x: nav.scrollLeft, tope: nav.scrollWidth - nav.clientWidth, nav: r(nav), cabecera: r(cab),
    fichasAbajo: Math.max(...fichas.map((f) => f.bottom)), fichasArriba: Math.min(...fichas.map((f) => f.top)),
    carril: carril && carril.offsetParent ? r(carril) : null, asa: carril && carril.offsetParent ? r(carril.firstElementChild) : null,
    color: carril && getComputedStyle(carril.firstElementChild).backgroundColor };
})()`);

async function comprobar(nav, anchos) {
  for (const ancho of anchos) {
    await c.tamano(ancho, 900);
    // Dos cuadros: la barra se pone al día al pintar, y con el equipo cargado eso tarda más que un tiempo fijo.
    await c.evaluar(`new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(() => r(true))); })`);
    const m = await mirar(nav);
    if (m.cabe) { exigir(false, `${nav} a ${ancho}: tenían que no caber`); continue; }
    if (!m.carril) { exigir(false, `${nav} a ${ancho}: no caben y no hay barra`); continue; }
    const bien = m.carril.y >= m.fichasAbajo && m.carril.abajo <= m.cabecera.abajo && Math.abs(m.carril.x - m.nav.x) < 1 && Math.abs(m.carril.ancho - m.nav.ancho) < 1;
    exigir(bien, `${nav} a ${ancho}: debajo de las fichas y dentro de la cabecera — ${JSON.stringify([m.fichasAbajo, m.carril, m.cabecera.abajo])}`);
    // Con dos fichas la cabecera mide lo mismo («Cabina», sola, es más baja que una sesión).
    const sin = await c.evaluar(`(() => { const nav = document.getElementById('${nav}'); [...nav.children].slice(2).forEach((x) => { x.style.display = 'none'; }); })()`).then(() => c.dormir(150)).then(() => mirar(nav));
    await c.evaluar(`[...document.getElementById('${nav}').children].forEach((x) => { x.style.display = ''; })`);
    exigir(sin.cabecera.alto === m.cabecera.alto, `${nav} a ${ancho}: la cabecera no crece (${sin.cabecera.alto} y ${m.cabecera.alto})`);
    await c.dormir(150);
  }
  // Se arrastra hasta el final, vuelve, y se puede pulsar en el carril.
  await c.evaluar(`document.getElementById('${nav}').scrollLeft = 0`);
  await c.dormir(100);
  let m = await mirar(nav);
  if (!m.carril) return;
  const y = m.asa.y + m.asa.alto / 2, enReposo = m.color;
  await arrastrar(m.asa.x + 8, m.asa.x + 8 + m.carril.ancho, y);
  const agarrada = await mirar(nav);
  exigir(Math.abs(agarrada.x - agarrada.tope) <= 1, `${nav}: arrastrada, llega al final (${agarrada.x} de ${agarrada.tope})`);
  exigir(Math.abs(agarrada.asa.x + agarrada.asa.ancho - agarrada.carril.x - agarrada.carril.ancho) <= 1, `${nav}: y el asa también`);
  exigir(agarrada.color !== enReposo && agarrada.color.includes('242, 193, 78'), `${nav}: dorada mientras se arrastra (${enReposo} → ${agarrada.color})`);
  await c.captura(join(P, `${nav}-arrastrando.png`));
  await raton('mouseReleased', m.asa.x + 8 + m.carril.ancho, y);
  await arrastrar(m.carril.x + 3, m.carril.x + 3, y);
  await raton('mouseReleased', m.carril.x + 3, y);
  await c.dormir(400);
  m = await mirar(nav);
  exigir(m.x <= 1, `${nav}: al pulsar el principio del carril, vuelve (${m.x})`);
  exigir(!m.color.includes('242, 193, 78'), `${nav}: suelta, deja de ser dorada (${m.color})`);
}

await c.tamano(1500, 900);
await c.ir(`${sitio}?escena=no#t=${llave}`);
await c.hasta(`document.querySelectorAll('#proyectos button').length > ${NOMBRES.length}`, 15000, 'los proyectos');
await c.dormir(400);
await comprobar('proyectos', [1500, 1024, 744, 400]);
exigir((await mirar('sesiones-abiertas')).carril === null, 'en la cabina no sale la de las sesiones');

await abrir();
await c.tamano(1500, 900);
await c.ir(`${sitio}?escena=no#t=${llave}`);
await c.hasta(`document.getElementById('ir-a-sesiones')?.hidden === false`, 15000, 'una abierta');
await c.clic('#ir-a-sesiones');
await c.dormir(400);
const una = await mirar('sesiones-abiertas');
exigir(una.cabe && una.carril === null, 'con una sesión cabe y no hay barra');
exigir((await mirar('proyectos')).carril === null, 'en el modo sesión no sale la de los proyectos');
for (let i = 0; i < 7; i += 1) await abrir();
await c.hasta(`document.querySelectorAll('#sesiones-abiertas > div').length === 8`, 15000, 'ocho sesiones');
await comprobar('sesiones-abiertas', [1500, 1024, 744, 400]);
await c.tamano(1500, 900);
await c.dormir(200);
await c.captura(join(P, 'sesiones.png'));

// Las demás: las del navegador, con los mismos colores.
const estilo = await c.evaluar(`(() => { const caja = document.createElement('div'); document.body.append(caja);
  const [barra, asa] = ['::-webkit-scrollbar', '::-webkit-scrollbar-thumb'].map((q) => getComputedStyle(caja, q)); const hecho = { ancho: barra.width, color: asa.backgroundColor, radio: asa.borderRadius, fina: getComputedStyle(caja).scrollbarWidth }; caja.remove(); return hecho; })()`);
exigir(estilo.fina === 'auto' && estilo.ancho === '10px' && estilo.color === enReposoDe(), `las demás, con el mismo color — ${JSON.stringify(estilo)}`);
function enReposoDe() { return 'rgba(168, 184, 255, 0.3)'; }
exigir(!c.consola.some((linea) => linea.startsWith('[excepción]')), `sin excepciones ${c.consola.filter((l) => l.startsWith('[excepción]')).join(' ')}`);
console.log(`· capturas en ${P}`);
c.cerrar();
process.exit();
