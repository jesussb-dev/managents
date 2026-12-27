import { existsSync, readFileSync } from 'node:fs';
import { conectar, escucharFlujo } from './cdp.mjs';

// Adjuntar un agente en una pestaña: se abre, enseña su contexto, volver a pulsar lleva a la misma, no se borra con ella
// abierta, se cierra de una pulsación (el agente sigue) y el botón de al lado va a Konsole. Con el agente de mentira:
//   AGENTE_DE_MENTIRA=1 RUTA_DEL_PROYECTO=<repo de juguete> python3 lanzar.py falso 8791 <carpeta>/datos-falso \
//     > <carpeta>/managents-falso.log
// Uso: node adjuntar-agente.mjs <carpeta> [puerto de Chrome]
const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const DATOS = `${P}/datos-falso`;
const SALIDA = process.env.CAPTURAS || P;
const token = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/#t=([\w-]+)/)[1];
const ID = 'cb35fa6e';
const TAREA = 'Añadir la prueba de la cola';
const comprobar = (cierto, que) => {
  if (!cierto) throw new Error(`No se cumple: ${que}`);
  console.log(`✓ ${que}`);
};
const lineas = (fichero) => (existsSync(`${DATOS}/${fichero}`) ? readFileSync(`${DATOS}/${fichero}`, 'utf8').trim().split('\n').map((l) => JSON.parse(l)) : []);
const topes = () => lineas('topes.log').map(([que]) => que).join(' ');
const PESTANAS = `[...document.querySelectorAll('[data-viva]')].filter((una) => una.innerText.includes('${TAREA}'))`;
const aviso = `document.getElementById('aviso').hidden ? '' : document.getElementById('aviso').textContent`;
const adjuntar = `[data-foco="adjuntar-${ID}"]`;

const flujo = escucharFlujo(8791, token);
const c = await conectar(Number(process.argv[3] || 9333));
await c.tamano(1500, 950);
await c.ir(`http://127.0.0.1:8791/?escena=no#t=${token}`);
await c.hasta(`!!document.querySelector('${adjuntar}')`, 20000, 'el agente de mentira');
await c.captura(`${SALIDA}/adjuntar-1-cabina.png`);
const alto = (foco) => c.evaluar(`(() => { const r = document.querySelector('[data-foco="${foco}"]').getBoundingClientRect(); return [r.left, r.right, r.height].map(Math.round); })()`);
const [dentro, fuera, registro] = [await alto(`adjuntar-${ID}`), await alto(`adjuntar-fuera-${ID}`), await alto(`registro-${ID}`)];
comprobar(dentro[1] < fuera[0] && fuera[1] <= registro[0], `los dos botones caben en su mitad (${dentro} · ${fuera} · ${registro})`);

// 1. La pestaña
await c.clic(adjuntar);
await c.hasta(`${PESTANAS}.length === 1 && ${PESTANAS}[0].dataset.activa === 'true'`, 10000, 'la pestaña con el nombre de la tarea, delante');
await flujo.hasta(() => flujo.texto().includes(`attach ${ID}`), 10000, 'la orden que se abre dentro');
comprobar(await c.evaluar(`document.body.innerText.includes('están en «Cambios»')`), '«En vivo» dice dónde están sus archivos');
comprobar(topes() === 'poner', 'antes de abrirla se le pone el tope');
comprobar(lineas('fuera.log').length === 0, 'no se abre Konsole');
await c.captura(`${SALIDA}/adjuntar-2-pestana.png`);

// 2. Volver a ella
await c.clic('[data-foco="volver"]');
await c.hasta(`!!document.querySelector('${adjuntar}')?.offsetParent && !document.querySelector('${adjuntar}').disabled`, 10000, 'la cabina');
await c.clic(adjuntar);
await c.hasta(`!document.querySelector('${adjuntar}')?.offsetParent`, 10000, 'otra vez la sesión');
comprobar(await c.evaluar(`${PESTANAS}.length`) === 1, 'volver a pulsar lleva a la misma pestaña');

// 3. Con ella abierta no se borra
await c.clic('[data-foco="volver"]');
await c.clic(`[data-foco="pedir-borrar-${ID}"]`);
await c.clic(`[data-foco="borrar-${ID}"]`);
await c.hasta(`(${aviso}).includes('abierta en una pestaña')`, 10000, 'que se niega a borrarlo y dice por qué');
await c.captura(`${SALIDA}/adjuntar-3-no-se-borra.png`);

// 4. Cerrarla: una pulsación, y el agente sigue en la lista
await c.hasta(`!document.querySelector('${adjuntar}').disabled`, 10000, 'el botón, otra vez');
await c.clic(adjuntar);
await c.hasta(`!document.querySelector('${adjuntar}')?.offsetParent`, 10000, 'la sesión');
comprobar(await c.evaluar(`${PESTANAS}[0].querySelector('[data-foco^="cerrar-"]').title`) === 'Cerrar la pestaña: el agente sigue', 'el aspa dice que el agente sigue');
await c.evaluar(`${PESTANAS}[0].querySelector('[data-foco^="cerrar-"]').click()`);
await c.hasta(`${PESTANAS}.length === 0`, 10000, 'la pestaña cerrada con una pulsación');
comprobar(topes().endsWith('renovar'), `al cerrarla se renueva el tope (${topes()})`);
comprobar(JSON.parse(readFileSync(`${DATOS}/agentes-falsos.json`, 'utf8')).length === 1, 'el agente sigue en la lista');

// 5. En la terminal externa
await c.clic('[data-foco="volver"]').catch(() => {});
await c.hasta(`!!document.querySelector('[data-foco="adjuntar-fuera-${ID}"]')?.offsetParent`, 10000, 'la cabina');
await c.clic(`[data-foco="adjuntar-fuera-${ID}"]`);
await c.hasta(`(${aviso}).includes('abierta en una terminal')`, 10000, 'el aviso de que se ha abierto fuera');
const [ultima] = lineas('fuera.log').slice(-1);
comprobar(ultima.orden.slice(1).join(' ') === `attach ${ID}`, 'el botón de al lado la abre en Konsole');
comprobar(await c.evaluar(`${PESTANAS}.length`) === 0, 'y no en una pestaña');
const errores = c.consola.filter((linea) => /error/i.test(String(linea)) && !/409/.test(String(linea)));
comprobar(errores.length === 0, `sin errores en la consola ${errores}`);
process.exit(0);
