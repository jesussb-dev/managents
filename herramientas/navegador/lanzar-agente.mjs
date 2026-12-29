import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

// Lanzar un agente una sola vez: «Lanzando…», su estado en la tarea, que repintar la lista no devuelva el botón, el
// segundo lanzamiento rechazado, y el botón otra vez al borrarlo. Con el agente simulado de la demostración:
//   LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_PASO=<carpeta>/paso python3 demo-con-agente.py > <carpeta>/demo.log
// El agente no avanza hasta que este guion se lo dice en `paso`: así da igual lo que tarden las capturas.
// Uso: node lanzar-agente.mjs <carpeta> [puerto de Chrome]
const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const SALIDA = process.env.CAPTURAS || P;
const [, base, token] = readFileSync(`${P}/demo.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
if (!existsSync(`${P}/paso`)) throw new Error('La demostración tiene que arrancar con MANAGENTS_DEMO_PASO=<carpeta>/paso');
const paso = (cual) => writeFileSync(`${P}/paso`, cual);
const comprobar = (cierto, que) => {
  if (!cierto) throw new Error(`No se cumple: ${que}`);
  console.log(`✓ ${que}`);
};
const RAMA = 'worktree-auto-anadir-pruebas-del-cambio-de-hora-en-los-1c4466';
const CAJA = `[...document.querySelectorAll('[data-lanzador="${RAMA}"]')].find((caja) => caja.offsetParent)`;
const OTRA = `[...document.querySelectorAll('[data-lanzador]:not([data-lanzador="${RAMA}"])')].find((caja) => caja.offsetParent)`;
const ELIGE_OTRA = `!!${OTRA}?.querySelector('[role="group"]')`;
const dice = `(${CAJA}?.innerText || '').replace(/\\s+/g, ' ').trim()`;
const boton = `${CAJA}?.querySelector('[data-foco^="agente-"]')`;

const c = await conectar(Number(process.argv[3] || 9333));
await c.tamano(1500, 950);
await c.ir('about:blank');
await c.dormir(300);
c.consola.length = 0;
await c.ir(`${base}/?escena=no#t=${token}`);
await c.hasta(`!!${boton} && !${boton}.disabled`, 20000, 'el botón, cuando ya se sabe que no hay agente');
await c.evaluar(`(() => { const de = window.fetch; window.__mandado = []; window.fetch = (ruta, mas) => {
  if (String(ruta).startsWith('/api/agente') && mas?.method === 'POST') window.__mandado.push([ruta, mas]);
  return de(ruta, mas); }; return true; })()`);

const lanzar = async () => {
  await c.evaluar(`${boton}.click()`);
  await c.hasta(`${CAJA}.querySelectorAll('[role="group"] button').length > 1`, 5000, 'la elección de modelo');
  // Dos clics seguidos en el mismo modelo: el segundo no manda nada.
  await c.evaluar(`(() => { const uno = ${CAJA}.querySelector('[role="group"] button'); uno.click(); uno.click(); return true; })()`);
};
const repintar = async () => {
  await c.evaluar(`(() => { const [tareas, otra] = document.querySelectorAll('[role="tab"]'); otra.click(); tareas.click(); return true; })()`);
};

// 1. Mientras se lanza
await lanzar();
comprobar(await c.evaluar(`${dice} === 'Lanzando…' && ${boton}.disabled`), 'elegido el modelo, dice «Lanzando…» y no se puede pulsar');
await c.captura(`${SALIDA}/lanzar-1-lanzando.png`);
await repintar();
comprobar(await c.evaluar(`${dice} === 'Lanzando…' && ${boton}.disabled`), 'repintar la lista no devuelve el botón');
comprobar(await c.evaluar('window.__mandado.length') === 1, 'dos clics mandan una sola orden');
const otra = `(async () => { const [ruta, mas] = window.__mandado[0]; const r = await fetch(ruta, mas); return r.status + ' ' + (await r.json()).error; })()`;
comprobar(/^409 .*ya se está lanzando/.test(await c.evaluar(otra)), 'otra ventana que lo pida a la vez recibe un 409');

// 2. En marcha, y sin acabar hasta que se le diga
await c.evaluar(`${OTRA}.querySelector('button').click()`);
paso('trabajar'); // con la otra elección ya abierta
await c.hasta(`${dice} === 'Trabajando…'`, 15000, 'su estado en la tarea');
comprobar(await c.evaluar(ELIGE_OTRA), 'la elección abierta en otra tarea no se cierra');
comprobar(await c.evaluar(`!${boton}`), 'con el agente en marcha no hay botón');
comprobar(/^409 .*ya tiene un agente/.test(await c.evaluar(otra)), 'y pedirlo da un 409');
await repintar();
comprobar(await c.evaluar(`${dice} === 'Trabajando…'`), 'tampoco al repintar');
await c.captura(`${SALIDA}/lanzar-2-trabajando.png`);

// 3. Parado y borrado
await c.clic('[data-foco^="parar-"]');
await c.hasta(`${dice}.startsWith('Parado sin acabar')`, 15000, 'parado');
comprobar(await c.evaluar(`!${boton} && ${dice}.includes('borra antes este agente')`), 'parado, dice qué hacer para lanzar otro');
await c.captura(`${SALIDA}/lanzar-3-parado.png`);
await c.clic('[data-foco^="pedir-borrar-"]');
await c.clic('[data-foco^="borrar-"]');
await c.hasta(`!!${boton} && !${boton}.disabled`, 15000, 'el botón, otra vez');
comprobar(await c.evaluar(dice) === 'Lanzar agente', 'borrado el agente, se puede lanzar otro');

// 4. Hasta el final
await lanzar();
await c.hasta(`${dice} === 'Trabajando…'`, 15000, 'en marcha otra vez');
paso('acabar');
await c.hasta(`!${CAJA} && document.body.innerText.includes('por revisar') && document.body.innerText.includes('Ha terminado')`, 30000, 'acaba');
comprobar(await c.evaluar(`[...document.querySelectorAll('[data-lanzador]')].some((caja) => caja.offsetParent && caja.innerText.includes('Lanzar agente'))`), 'la otra tarea conserva su botón');
comprobar(true, 'al acabar, la tarea pasa a «por revisar» sin recargar');
await c.captura(`${SALIDA}/lanzar-4-acabado.png`);
const errores = c.consola.filter((linea) => /^\[(error|excepción)/.test(linea) && !linea.includes('409'));
comprobar(!errores.length, `sin errores en la consola ${errores.join(' ¦ ')}`);
process.exit(0);
