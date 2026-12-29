import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

// Aprobar el trabajo de un agente: la confirmación, que no se fusione hasta que pase la CI, que diga por qué si no pasa,
// dejarla, volver a intentarlo sin aprobarlo otra vez, y lo que queda hecho al fusionarse. Con el agente simulado de la
// demostración y un GitHub de mentira en una carpeta que no exista:
//   LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_GITHUB=<carpeta>/github python3 demo-con-agente.py > <carpeta>/demo.log
// Uso: node aprobar-agente.mjs <carpeta> [puerto de Chrome]
const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const SALIDA = process.env.CAPTURAS || P;
const [, base, token] = readFileSync(`${P}/demo.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
const comprobar = (cierto, que) => {
  if (!cierto) throw new Error(`No se cumple: ${que}`);
  console.log(`✓ ${que}`);
};
const git = (...orden) => execFileSync('git', ['-C', `${P}/github/github.com/yo/faro.git`, ...orden], { encoding: 'utf8' }).trim();
const ci = (como) => writeFileSync(`${P}/github/ci`, como);
const RAMA = 'worktree-auto-anadir-pruebas-del-cambio-de-hora-en-los-1c4466';
const LANZADOR = `[...document.querySelectorAll('[data-lanzador="${RAMA}"]')].find((caja) => caja.offsetParent)`;
const CAJA = `document.querySelector('dialog[open] [data-aprobar]')`;
const TARJETA = `document.querySelector('[data-foco^="informe-"]')?.closest('li')`;
const dice = (de) => `(${de}?.innerText || '').replace(/\\s+/g, ' ')`;
const pulsar = (foco) => c.evaluar(`(() => { document.querySelector('[data-foco="${foco}"]').click(); return true; })()`);

const c = await conectar(Number(process.argv[3] || 9333));
await c.tamano(1500, 950);
await c.ir('about:blank');
await c.dormir(300);
c.consola.length = 0;
await c.ir(`${base}/?escena=no#t=${token}`);
await c.hasta(`${LANZADOR}?.querySelector('button')?.disabled === false`, 20000, 'el botón de lanzar');
await c.evaluar(`${LANZADOR}.querySelector('button').click()`);
await c.hasta(`${LANZADOR}.querySelectorAll('[role="group"] button').length > 1`, 5000, 'la elección de modelo');
await c.evaluar(`${LANZADOR}.querySelector('[role="group"] button').click()`);

// 1. Mientras trabaja no se aprueba nada
await c.hasta(`!!${TARJETA}`, 10000, 'su tarjeta');
const id = await c.evaluar(`${TARJETA}.querySelector('[data-foco^="informe-"]').dataset.foco.slice(8)`);
const abrir = async () => {
  await pulsar(`informe-${id}`);
  await pulsar('nav-cambios');
  await c.hasta(`!!${CAJA}`, 10000, 'si se puede aprobar');
};
await abrir();
comprobar(await c.evaluar(`${dice(CAJA)}.includes('No se puede aprobar: El agente no ha terminado') && !${CAJA}.querySelector('button')`), 'mientras trabaja se dice por qué no se puede');

// 2. La confirmación
await c.hasta(`!!${CAJA}?.querySelector('[data-foco="aprobar"]')`, 30000, 'el botón, al acabar');
await c.captura(`${SALIDA}/aprobar-1-boton.png`);
await pulsar('aprobar');
await c.hasta(`${dice(CAJA)}.includes('se fusiona sola cuando pase la CI')`, 3000, 'la confirmación');
comprobar(await c.evaluar('document.activeElement.dataset.foco') === 'si-aprobar', 'dice qué va a pasar, con el teclado en «Sí, aprobar»');
await c.captura(`${SALIDA}/aprobar-2-confirmar.png`);
await pulsar('no-aprobar');
await c.hasta(`!!${CAJA}.querySelector('[data-foco="aprobar"]')`, 3000, 'el botón otra vez');
comprobar(git('branch', '--list', RAMA) === '', 'cancelar no sube nada');

// 3. Aprobado, y la CI sin acabar
await pulsar('aprobar');
await c.hasta(`!!${CAJA}.querySelector('[data-foco="si-aprobar"]')`, 3000, 'la confirmación');
await c.evaluar(`(() => { const si = document.querySelector('[data-foco="si-aprobar"]'); si.click(); si.click(); return true; })()`);
await c.hasta(`${dice(CAJA)}.includes('se fusionará cuando pase la CI PR n.º 7 Falta: Pruebas.')`, 10000, 'a la espera de la CI');
comprobar(await c.evaluar(`!${CAJA}.querySelector('button') && ${CAJA}.querySelector('a').href.endsWith('/pull/7')`), 'con su PR enlazada y sin botón que pulsar otra vez');
await c.captura(`${SALIDA}/aprobar-3-espera.png`);
const antes = git('rev-parse', 'main');
await c.dormir(3000);
comprobar(git('rev-parse', 'main') === antes, 'sin la CI en verde no se fusiona');

// 3b. Se deja, y se vuelve a intentar con la misma PR
await pulsar(`dejar-${id}`);
await c.hasta(`${dice(TARJETA)}.includes('No se ha fusionado PR n.º 7 Lo has dejado: ManAgents ya no lo fusiona.')`, 10000, 'que se ha dejado');
comprobar(await c.evaluar(`!${TARJETA}.querySelector('[data-foco="dejar-${id}"]') && !!${TARJETA}.querySelector('[data-foco="reintentar-${id}"]')`), 'dejada, ya no se puede dejar pero sí volver a intentar');
await c.captura(`${SALIDA}/aprobar-3b-dejada.png`);
await pulsar(`reintentar-${id}`);
await c.hasta(`${dice(TARJETA)}.includes('PR n.º 7 Falta: Pruebas.') && !!${TARJETA}.querySelector('[data-foco="dejar-${id}"]')`, 20000, 'a la espera de la CI otra vez');
await c.captura(`${SALIDA}/aprobar-3c-otra-vez.png`);

// 4. La CI falla
ci('mal');
await c.hasta(`${dice(CAJA)}.includes('No se ha fusionado PR n.º 7 La CI no ha pasado: Pruebas.')`, 10000, 'por qué no se ha fusionado');
await c.captura(`${SALIDA}/aprobar-4-mal.png`);
await c.evaluar(`(() => { document.querySelector('dialog[open]').close(); return true; })()`);
await c.hasta(`${dice(TARJETA)}.includes('La CI no ha pasado: Pruebas.')`, 10000, 'también en la tarjeta');
comprobar(git('rev-parse', 'main') === antes, 'con la CI en rojo no se fusiona, y la tarjeta dice por qué');
await c.captura(`${SALIDA}/aprobar-5-tarjeta.png`);

// 5. Arreglada, se vuelve a intentar sin aprobar otra vez
ci('bien');
await pulsar(`reintentar-${id}`);
await c.hasta(`${dice(TARJETA)}.includes('Fusionado PR n.º 7')`, 15000, 'fusionado');
comprobar(git('rev-parse', 'main') !== antes && git('rev-parse', 'main^2') === git('rev-parse', RAMA), 'fusionado, con la rama del agente dentro');
await c.hasta(`${dice(TARJETA)}.includes('Conservado')`, 5000, 'el informe conservado');
await c.hasta(`!${LANZADOR}`, 5000, 'la tarea, hecha');
await c.captura(`${SALIDA}/aprobar-6-fusionado.png`);
await abrir();
comprobar(await c.evaluar(`${dice(CAJA)}.trim() === 'Fusionado PR n.º 7'`), 'en «Cambios» queda dicho, sin botón');
for (const ancho of [700, 420]) {
  await c.tamano(ancho, 950);
  await c.dormir(200);
  comprobar(await c.evaluar(`${CAJA}.scrollWidth <= ${CAJA}.clientWidth`), `cabe a ${ancho}`);
}
comprobar(c.consola.length === 0, `la consola, limpia ${JSON.stringify(c.consola)}`);
process.exit(0);
