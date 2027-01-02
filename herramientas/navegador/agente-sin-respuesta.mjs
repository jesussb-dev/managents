// ManAgents se queda colgado al lanzar un agente, al aprobar su trabajo, al marcar una tarea y al leer el proyecto: los botones
// vuelven, no se da por fallido lo que puede haberse cumplido, no se ofrece lanzar otro sin saber si ya hay uno, y al recuperarse
// se ve cómo ha quedado. Se le para de verdad (SIGSTOP) y se le deja seguir. En la página, las esperas duran la veinteava parte.
// Con el agente simulado de la demostración y su GitHub de mentira (`<carpeta>/github` no puede existir). Acaba con código 1 si
// algo va mal.
//   LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_GITHUB=<carpeta>/github python3 demo-con-agente.py > <carpeta>/demo.log 2>&1 &
// node agente-sin-respuesta.mjs <carpeta> <pid de ese ManAgents> [puerto de Chrome]
import { readFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const [P, PID, PUERTO] = process.argv.slice(2);
if (!P || !(Number(PID) > 1)) throw new Error('Faltan la carpeta de trabajo y el pid del ManAgents de prueba (ver LEEME.md)');
const [, base, token] = readFileSync(`${P}/demo.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
const colgar = () => process.kill(Number(PID), 'SIGSTOP');
const seguir = () => process.kill(Number(PID), 'SIGCONT');
process.on('exit', seguir);

const c = await conectar(Number(PUERTO || 9333));
await c.tamano(1500, 950);
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  const tope = AbortSignal.timeout.bind(AbortSignal);
  AbortSignal.timeout = (ms) => tope(ms / 20);
})()` });
await c.ir(`${base}/?escena=no#t=${token}`);

let mal = 0;
const mira = (que, bien, dato = '') => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que}${bien || dato === '' ? '' : ` · ${dato}`}`); };
const AVISO = `(document.getElementById('aviso').hidden ? '' : document.getElementById('aviso').textContent)`;
const llega = async (que, expresion, plazo = 15000) => mira(que, Boolean(await c.hasta(expresion, plazo).catch(() => false)), await c.evaluar(AVISO));
const sinAviso = () => c.evaluar(`document.getElementById('aviso').hidden = true`);
const SIN_SABERSE = 'puede haberla cumplido';
const RAMA = 'worktree-auto-anadir-pruebas-del-cambio-de-hora-en-los-1c4466';
const LANZADOR = `[...document.querySelectorAll('[data-lanzador="${RAMA}"]')].find((caja) => caja.offsetParent)`;
const TARJETA = `document.querySelector('[data-foco^="informe-"]')?.closest('li')`;
const CAJA = `document.querySelector('dialog[open] [data-aprobar]')`;
const pulsar = (foco) => c.evaluar(`(() => { document.querySelector('[data-foco="${foco}"]').click(); return true; })()`);
const agentes = () => c.evaluar(`fetch('/api/agentes?nombre=' + encodeURIComponent(document.querySelector('h1').textContent), { headers: { 'X-ManAgents-Token': '${token}' } }).then((r) => r.json()).then((d) => d.agentes.length)`);

// 1. Lanzar
await c.hasta(`${LANZADOR}?.querySelector('button')?.disabled === false`, 20000, 'el botón de lanzar');
await c.evaluar(`${LANZADOR}.querySelector('button').click()`);
await c.hasta(`${LANZADOR}.querySelectorAll('[role="group"] button').length > 0`, 5000, 'la elección de modelo');
colgar();
await c.evaluar(`${LANZADOR}.querySelector('[role="group"] button').click()`);
await llega('lanzar: si no contesta, lo dice sin darlo por fallido', `${AVISO}.includes('${SIN_SABERSE}')`);
mira('y no ofrece lanzar otro', await c.evaluar(`/Lanzar agente/.test(${LANZADOR}.innerText) && ${LANZADOR}.querySelector('button').disabled`), await c.evaluar(`${LANZADOR}.innerText`));
await c.captura(`${P}/lanzar-sin-respuesta.png`);
seguir();
await llega('al recuperarse sale el que se había lanzado', `!!${TARJETA}`, 20000);
mira('y es uno solo', await agentes() === 1);

// 2. Aprobar
const id = await c.evaluar(`${TARJETA}.querySelector('[data-foco^="informe-"]').dataset.foco.slice(8)`);
await pulsar(`informe-${id}`);
await pulsar('nav-cambios');
await c.hasta(`!!${CAJA}?.querySelector('[data-foco="aprobar"]')`, 40000, 'el botón de aprobar, al acabar el agente');
await sinAviso();
await pulsar('aprobar');
await c.hasta(`!!${CAJA}.querySelector('[data-foco="si-aprobar"]')`, 3000, 'la confirmación');
colgar();
await pulsar('si-aprobar');
await llega('aprobar: si no contesta, lo dice en su ventana', `${CAJA}?.innerText.includes('${SIN_SABERSE}')`);
mira('y el botón vuelve', await c.evaluar(`${CAJA}?.querySelector('[data-foco="aprobar"]')?.disabled === false`));
await c.captura(`${P}/aprobar-sin-respuesta.png`);
seguir();
await llega('al recuperarse sale aprobado, sin la duda', `/se fusionará cuando pase la CI/.test(${CAJA}?.innerText) && !${CAJA}.innerText.includes('${SIN_SABERSE}')`, 25000);
await c.captura(`${P}/aprobar-recuperado.png`);
await c.evaluar(`document.querySelector('dialog[open]').close()`);

// 3. Marcar una tarea
const CASILLA = `[...document.querySelectorAll('input.casilla')].find((una) => una.offsetParent && !una.checked)`;
const linea = await c.evaluar(`${CASILLA}.dataset.linea`);
const SUYA = `[...document.querySelectorAll('input[data-linea="${linea}"]')].find((una) => una.offsetParent)`;
await sinAviso();
colgar();
await c.evaluar(`${SUYA}.click()`);
await llega('marcar: si no contesta, lo dice sin darlo por fallido', `${AVISO}.includes('${SIN_SABERSE}')`);
mira('y la casilla vuelve como estaba', await c.evaluar(`!${SUYA}.disabled && !${SUYA}.checked`));
// 4. Leer el proyecto, aún colgado
await sinAviso();
await c.evaluar(`document.getElementById('actualizar').click()`);
await llega('leer el proyecto: dice que no responde', `${AVISO}.includes('ManAgents no responde')`);
await llega('y deja de girar', `!document.getElementById('actualizar').firstElementChild.classList.contains('animate-spin')`);
seguir();
await c.dormir(1000);
await c.evaluar(`document.getElementById('actualizar').click()`);
await llega('al recuperarse sale marcada', `${SUYA}?.checked`);

console.log(mal ? `${mal} mal` : 'todo bien');
process.exit(mal ? 1 : 0);
