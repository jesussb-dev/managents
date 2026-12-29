// ManAgents se queda colgado con una orden a medias o mientras se leen las tareas archivadas: los botones vuelven, se dice sin
// afirmar que haya fallado, y al recuperarse se ve cómo ha quedado todo. Se le para de verdad (SIGSTOP) y se le deja seguir:
// lo que se le mandó lo hace entonces, sin nadie esperando la respuesta. En la página, las esperas duran la décima parte.
// Acaba con código 1 si algo va mal.
//   AGENTE_DE_MENTIRA=1 SERVICIO_DE_PRUEBA=1 RUTA_DEL_PROYECTO=<repo de juguete> python3 lanzar.py falso 8791 \
//     <carpeta>/datos-falso > <carpeta>/managents-falso.log 2>&1 &
// node ordenes-sin-respuesta.mjs <carpeta> <pid de ese ManAgents>
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const [P, PID] = process.argv.slice(2);
if (!P || !(Number(PID) > 1)) throw new Error('Faltan la carpeta de trabajo y el pid del ManAgents de prueba (ver LEEME.md)');
const NOTAS = `${P}/datos-falso/Boveda/Proyectos/ManAgents`;
const [, base, token] = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
writeFileSync(`${NOTAS}/Tareas-hechas.md`, '# Tareas hechas — ManAgents\n\n- [x] 2026-12-20 · La de ayer\n');
const colgar = () => process.kill(Number(PID), 'SIGSTOP');
const seguir = () => process.kill(Number(PID), 'SIGCONT');
process.on('exit', seguir);

const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.tamano(1500, 950);
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  const tope = AbortSignal.timeout.bind(AbortSignal);
  AbortSignal.timeout = (ms) => tope(ms / 10);
})()` });
await c.ir(`${base}/?escena=no#t=${token}`);

let mal = 0;
const mira = (que, bien, dato = '') => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que}${bien || dato === '' ? '' : ` · ${dato}`}`); };
const foco = (cual) => `document.querySelector('[data-foco="${cual}"]')`;
const AVISO = `(document.getElementById('aviso').hidden ? '' : document.getElementById('aviso').textContent)`;
const VENTANA = `document.querySelector('dialog[aria-labelledby="titulo-registro"]')`;
const llega = async (que, expresion, plazo = 15000) => mira(que, Boolean(await c.hasta(expresion, plazo).catch(() => false)), await c.evaluar(AVISO));
const NO_SE_SABE = `/no ha contestado a la orden sobre «.+puede haberla cumplido|has not answered the command on “.+may have carried it out/.test(${AVISO})`;
const NO_RESPONDE = `/ManAgents no responde|ManAgents is not responding/.test(${AVISO})`;
const sinAviso = () => c.evaluar(`document.getElementById('aviso').hidden = true`);
const mandar = (cuerpo, ruta = 'agente') => c.evaluar(`fetch('/api/${ruta}', { method: 'POST',
  headers: { 'X-ManAgents-Token': '${token}', 'Content-Type': 'application/json' }, body: JSON.stringify({ proyecto: 'ManAgents', ...${JSON.stringify(cuerpo)} }) })
  .then(async (r) => [r.status, (await r.json()).error || ''])`);
const AGENTE = 'cb35fa6e';
const SERVICIO = 'prueba-sin-respuesta';

await c.hasta(`${foco(`arrancar-${SERVICIO}`)} && ${foco(`conservar-${AGENTE}`)} && ${foco('archivadas')}`, 20000, 'el servicio, el agente y las archivadas');

// 1. Un servicio.
await c.clic(`[data-foco="arrancar-${SERVICIO}"]`);
await llega('el servicio arranca', foco(`parar-${SERVICIO}`));
await sinAviso();
colgar();
await c.clic(`[data-foco="parar-${SERVICIO}"]`);
mira('con la orden en camino, su botón se desactiva', await c.evaluar(`${foco(`parar-${SERVICIO}`)}.disabled`));
await llega('si no contesta, lo dice sin darla por fallida', NO_SE_SABE);
mira('y el botón vuelve', await c.evaluar(`!${foco(`parar-${SERVICIO}`)}.disabled`));
await c.captura(`${P}/orden-servicio.png`);
seguir();
await llega('al recuperarse se ve que la había cumplido', `${foco(`arrancar-${SERVICIO}`)} && !${foco(`arrancar-${SERVICIO}`)}.disabled`);
await sinAviso();

// 2. Las archivadas.
colgar();
await c.clic('[data-foco="archivadas"]');
mira('la ventana se abre', await c.evaluar(`${VENTANA}.open`));
await llega('si no contesta, lo dice', NO_RESPONDE);
mira('y la ventana se cierra', await c.evaluar(`!${VENTANA}.open`));
await c.captura(`${P}/archivadas-no-responde.png`);
await sinAviso();
await c.clic('[data-foco="archivadas"]');
await c.evaluar(`${VENTANA}.close()`);
await c.clic(`[data-foco="registro-${AGENTE}"]`);
seguir();
await llega('si se cierra y se abre otra cosa, se lee la otra', `/Escribo la prueba de la cola/.test(${VENTANA}.innerText)`);
await c.dormir(2500);
mira('y lo de antes ni la cierra ni avisa', await c.evaluar(`${VENTANA}.open && /Escribo la prueba/.test(${VENTANA}.innerText) && ${AVISO} === ''`), await c.evaluar(AVISO));
await c.evaluar(`${VENTANA}.close()`);
await c.clic('[data-foco="archivadas"]');
await llega('y al volver a abrirlas, se leen', `/La de ayer/.test(${VENTANA}.innerText)`);
await c.evaluar(`${VENTANA}.close()`);

// 3. Un agente: conservarlo y borrarlo, que además cambian las notas del proyecto.
colgar();
await c.clic(`[data-foco="conservar-${AGENTE}"]`);
mira('con la orden en camino, los del agente se desactivan', await c.evaluar(`${foco(`conservar-${AGENTE}`)}.disabled && ${foco(`adjuntar-${AGENTE}`)}.disabled`));
await llega('si no contesta, lo dice sin darla por fallida', NO_SE_SABE, 30000);
mira('y los botones vuelven', await c.evaluar(`!${foco(`conservar-${AGENTE}`)}.disabled && !${foco(`adjuntar-${AGENTE}`)}.disabled`));
await c.captura(`${P}/orden-agente.png`);
seguir();
await llega('al recuperarse sale conservado', `!${foco(`conservar-${AGENTE}`)}`, 45000);
await llega('y se vuelve a leer el proyecto', foco('informes-guardados'));
const guardados = () => readdirSync(`${NOTAS}/Informes`).map((uno) => readFileSync(`${NOTAS}/Informes/${uno}`, 'utf8'));
const antes = guardados();
mira('repetida, contesta lo mismo y no cambia nada', (await mandar({ accion: 'conservar', id: AGENTE }))[0] === 200 && antes.length === 2 && JSON.stringify(guardados()) === JSON.stringify(antes));
await sinAviso();
colgar();
await c.clic(`[data-foco="pedir-borrar-${AGENTE}"]`);
await c.clic(`[data-foco="borrar-${AGENTE}"]`);
await llega('borrarlo sin respuesta también lo dice', NO_SE_SABE, 30000);
seguir();
await llega('y al recuperarse ya no está', `!${foco(`registro-${AGENTE}`)}?.offsetParent`, 45000); // sin ninguno, el bloque se oculta con lo que tenía
const repetida = await mandar({ accion: 'borrar', id: AGENTE });
mira('repetida, dice que ya no está', repetida[0] === 404, repetida.join(' '));
mira('y lo conservado sigue', JSON.stringify(guardados()) === JSON.stringify(antes));

console.log(mal ? `${mal} mal` : 'todo bien');
process.exit(mal ? 1 : 0);
