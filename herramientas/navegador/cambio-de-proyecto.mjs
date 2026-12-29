// Pasar de un proyecto a otro: que se vea el elegido aunque sus datos lleguen antes que los del anterior, que el sistema
// de antes no siga girando mientras tanto, que los planetas salgan igual de deprisa sean pocos o muchos, y que se puedan
// apuntar. Y que marcar, archivar o lanzar un agente cambie siempre las tareas que se veían al pulsar, y ninguna otra.
// Cambia las notas: necesita una demostración recién arrancada. Acaba con código 1 si algo va mal.
// node cambio-de-proyecto.mjs <carpeta de trabajo> [tareas]   (con la demostración, y un Chrome que use la gráfica; con
// «tareas» solo mira las tareas, y vale cualquiera; ver LEEME.md)
import { readFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const [P, PARTE] = process.argv.slice(2);
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const direccion = readFileSync(`${P}/demo.log`, 'utf8').match(/http:\/\/127\.0\.0\.1:\d+\/\S*#t=[\w-]+/)[0];
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.enviar('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'no-preference' }] });
await c.tamano(1440, 900);
await c.ir(direccion);
await c.hasta(`document.querySelectorAll('.cifra-cuerpo').length > 0`, 20000, 'planetas');

let mal = 0;
const mira = (que, bien, dato = '') => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que}${dato === '' ? '' : ` · ${dato}`}`); };
const pulsar = (nombre) => c.evaluar(`[...document.querySelectorAll('#proyectos button')].find((b) => b.textContent.trim().startsWith('${nombre}')).click()`);
const titulo = () => c.evaluar(`document.querySelector('h1').textContent`);
const rotulos = (cuales = '') => c.evaluar(`document.querySelectorAll('.cifra-cuerpo${cuales}').length`);
// `tarda`: lo que se retrasa la respuesta de cada proyecto, en ms. `muchas`: el que pasa a tener 50 sesiones. `falla`: el que da error.
// `retiene`: la orden de marcar o archivar se queda parada «antes» de llegar al servidor, o «despues» de cumplirse, hasta
// `soltar()`; y el proyecto que lleva su nombre, hasta `soltar('…')`. `pedidas`: esas órdenes y las de lanzar un agente, que
// no se envían.
await c.evaluar(`(() => {
  window.montaje = { tarda: {}, muchas: null, falla: null, retiene: [], pedidas: [] };
  const deVerdad = window.fetch;
  let retenidas = [];
  window.retenida = (que) => retenidas.some((una) => una.que === que);
  let pendientes = 0;
  window.enMarcha = () => pendientes - retenidas.length;
  window.soltar = (que) => {
    for (const una of retenidas) if (una.que === que) una.seguir();
    retenidas = retenidas.filter((una) => una.que !== que);
  };
  const paso = (que) => window.montaje.retiene.includes(que) && new Promise((seguir) => { retenidas.push({ que, seguir }); });
  window.fetch = async (...pedido) => {
    pendientes += 1;
    try { return await montado(...pedido); } finally { pendientes -= 1; }
  };
  const montado = async (ruta, ...resto) => {
    if (resto[0]?.body && /api\\/(tarea|archivar|agente)$/.test(ruta)) {
      window.montaje.pedidas.push({ ruta, ...JSON.parse(resto[0].body) });
      if (ruta === '/api/agente') return new Response(JSON.stringify({ error: 'no se lanza' }), { status: 400, headers: { 'Content-Type': 'application/json' } });
      await paso('antes');
      const respuesta = await deVerdad(ruta, ...resto);
      await paso('despues');
      return respuesta;
    }
    const nombre = String(ruta).match(/api\\/proyecto\\?nombre=([^&]+)/)?.[1];
    const respuesta = await deVerdad(ruta, ...resto);
    if (!nombre) return respuesta;
    await new Promise((r) => setTimeout(r, window.montaje.tarda[nombre] || 0));
    await paso(nombre);
    if (nombre === window.montaje.falla) throw new TypeError('sin red');
    if (nombre !== window.montaje.muchas) return respuesta;
    const datos = await respuesta.json();
    datos.sesiones = Array.from({ length: 50 }, (_, i) => ({ ...datos.sesiones[i % datos.sesiones.length], id: 'de-mas-' + i, contexto: 20000 + 5000 * i }));
    datos.planetas = datos.sesiones.map((sesion, i) => ({ ...datos.planetas[i % datos.planetas.length], id: sesion.id, sesion: sesion.id, contexto: sesion.contexto }));
    return new Response(JSON.stringify(datos), { headers: { 'Content-Type': 'application/json' } });
  };
})()`);
const montar = (cambios) => c.evaluar(`Object.assign(window.montaje, { tarda: {}, muchas: null, falla: null, retiene: [], pedidas: [] }, ${JSON.stringify(cambios)})`);

if (PARTE !== 'tareas') {
  // Dos proyectos seguidos, y el primero contesta el último.
  await montar({ tarda: { Marea: 900 } });
  await pulsar('Marea');
  await c.dormir(100);
  await pulsar('Faro');
  await c.dormir(1800);
  mira('se queda el último elegido, aunque el anterior conteste después', await titulo() === 'Faro', await titulo());

  await montar({ tarda: { Marea: 900 } });
  await pulsar('Marea');
  await c.dormir(500);
  mira('al elegir otro, el sistema de antes se va sin esperar a los datos', await rotulos() === 0, await rotulos());
  await c.hasta(`document.querySelector('h1').textContent === 'Marea'`, 5000, 'Marea');

  await montar({ muchas: 'Faro' });
  await pulsar('Faro');
  await c.hasta(`document.querySelectorAll('.cifra-cuerpo').length === 50`, 5000, '50 planetas');
  await c.dormir(1500);
  const pronto = await rotulos(':not([hidden])');
  await c.captura(`${P}/cambio-muchas.png`);
  await c.dormir(3500);
  const alFinal = await rotulos(':not([hidden])');
  mira('50 planetas han salido en segundo y medio', alFinal > 30 && pronto > 0.85 * alFinal, `${pronto} de ${alFinal}`);

  let apuntados = 0;
  for (let i = 0; i < 6; i += 1) {
    const [x, y] = await c.evaluar(`(() => { const l = [...document.querySelectorAll('.cifra-cuerpo:not([hidden])')], r = l[Math.floor(l.length * ${i} / 6)].getBoundingClientRect(); return [r.left - 10, r.top + 8]; })()`);
    await c.enviar('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    await c.dormir(150);
    if (await c.evaluar(`!document.querySelector('.ficha-cuerpo').hidden && document.querySelectorAll('li[data-sobre="true"]').length === 1`)) apuntados += 1;
  }
  mira('al apuntar a un planeta sale su ficha y se marca su sesión', apuntados >= 5, `${apuntados} de 6`);

  await montar({ falla: 'Marea' });
  await pulsar('Marea');
  await c.dormir(1500);
  mira('si el otro no se puede leer, vuelve el de antes', await titulo() === 'Faro' && await rotulos() > 0, `${await titulo()}, ${await rotulos()} planetas`);
  await montar({});
  await pulsar('Marea');
  await c.dormir(1200);
  mira('y se puede volver a pulsar', await titulo() === 'Marea', await titulo());
}

// Las tareas. Se ven en dos sitios, la cabina y la columna del modo sesión, y los dos tienen que decir lo mismo.
const NOTAS = `document.querySelector('section[aria-label="Notas del proyecto"]')`;
const COLUMNA = `document.querySelector('[role="tabpanel"][aria-label="Tareas del proyecto"]')`;
const [UMBRAL, HORA, LECTURA, PREVISION] = ['Guardar un umbral', 'Añadir pruebas', 'Enseñar en la página', 'Decidir cada cuánto'];
const fila = (texto) => `[...${NOTAS}.querySelectorAll('li.tarea')].find((f) => f.textContent.includes('${texto}'))`;
const marcar = (texto) => c.evaluar(`${fila(texto)}.querySelector('input').click()`);
const archivar = () => c.evaluar(`${NOTAS}.querySelector('button.archivar').click()`);
const aviso = () => c.evaluar(`document.getElementById('aviso').hidden ? '' : document.getElementById('aviso').textContent`);
const pedidas = () => c.evaluar(`window.montaje.pedidas.map((una) => una.proyecto).join()`);
const abiertas = (nombre) => c.evaluar(`Number([...document.querySelectorAll('#proyectos button')].find((b) => b.textContent.trim().startsWith('${nombre}')).querySelector('[title*="abierta"]').title.match(/(\\d+) tareas? abierta/)[1])`);
// «[x] texto» de cada tarea, o por qué no vale.
const tareas = async () => {
  const [una, otra] = await c.evaluar(`[${NOTAS}, ${COLUMNA}].map((sitio) => [...sitio.querySelectorAll('li.tarea')].map((f) => (f.querySelector('input').checked ? '[x] ' : '[ ] ') + f.querySelector('label > span:last-child').textContent.slice(0, 22)).join(' | '))`);
  return una === otra ? una : `la cabina dice «${una}» y la columna «${otra}»`;
};
const soltar = (que) => c.evaluar(`window.soltar('${que}')`);
// Hasta que acaba todo lo pedido, menos lo retenido.
const quieto = async () => { await c.dormir(200); await c.hasta(`window.enMarcha() === 0`, 15000, 'que acabe lo pedido'); await c.dormir(200); };
const llega = (nombre) => c.hasta(`document.querySelector('h1').textContent === '${nombre}'`, 15000, nombre);
const ver = async (nombre) => {
  await montar({});
  if (await titulo() !== nombre) await pulsar(nombre);
  await llega(nombre);
  await quieto();
};
await ver('Marea');
const deMarea = await tareas();

await ver('Faro');
await montar({ retiene: ['despues'] });
await marcar(UMBRAL);
await pulsar('Marea');
await llega('Marea');
await soltar('despues');
await quieto();
mira('marcar y cambiar de proyecto: se ven las tareas del nuevo', await titulo() === 'Marea' && await tareas() === deMarea, await tareas());
mira('y la barra cuenta la marcada en el suyo', await abiertas('Faro') === 3 && await abiertas('Marea') === 2, `Faro ${await abiertas('Faro')}, Marea ${await abiertas('Marea')}`);

await ver('Faro');
await montar({ retiene: ['despues'] });
await archivar();
await pulsar('Marea');
await llega('Marea');
await soltar('despues');
await quieto();
mira('archivar y cambiar de proyecto: el nuevo no cambia', await tareas() === deMarea && await c.evaluar(`!${NOTAS}.querySelector('[data-foco="archivadas"]')`), await tareas());
mira('y se avisa de que se archivaron', (await aviso()).includes('2 tareas archivadas'), await aviso());

await ver('Faro');
await montar({ retiene: ['antes'] });
await marcar(PREVISION);
await pulsar('Marea');
await llega('Marea');
await pulsar('Faro');
await llega('Faro');
const alVolver = await tareas();
await soltar('antes');
await quieto();
mira('marcar, irse y volver antes de que se escriba: acaba marcada', alVolver.includes('[ ] Decidir') && (await tareas()).includes('[x] Decidir'), await tareas());

// La carga de la vuelta lee las notas antes de que se escriba la marca, y llega la última.
await ver('Faro');
await montar({ retiene: ['antes', 'Faro'] });
await marcar(LECTURA);
await pulsar('Marea');
await pulsar('Faro');
await c.hasta(`window.retenida('Faro')`, 15000, 'la lectura de antes');
await c.evaluar(`window.montaje.retiene = []`);
await soltar('antes');
await quieto();
await soltar('Faro');
await quieto();
mira('y si al volver llega tarde una lectura de antes, también', (await tareas()).includes('[x] Enseñar'), await tareas());

// Mientras se lee el elegido siguen a la vista las del anterior: lo que se pulse es suyo.
await ver('Faro');
await montar({ retiene: ['Marea'] });
await pulsar('Marea');
await marcar(PREVISION);
await quieto();
mira('marcar una de las de antes mientras llega el elegido: va a su proyecto', await pedidas() === 'Faro' && !(await aviso()).includes('ya no está'), `${await pedidas()} ${await aviso()}`);
await soltar('Marea');
await llega('Marea');
await quieto();
mira('y el elegido acaba con las suyas', await tareas() === deMarea, await tareas());

await ver('Faro');
await montar({ retiene: ['Marea'] });
await pulsar('Marea');
await archivar();
await quieto();
mira('archivar las de antes mientras llega el elegido: también', await pedidas() === 'Faro', await pedidas());
await soltar('Marea');
await llega('Marea');

await ver('Faro');
await c.hasta(`${fila(HORA)}.querySelector('[data-foco^="agente-"]:not([disabled])')`, 15000, '«Lanzar agente»');
await c.evaluar(`${fila(HORA)}.querySelector('[data-foco^="agente-"]').click()`);
await montar({ retiene: ['Marea'] });
await pulsar('Marea');
await c.evaluar(`${fila(HORA)}.querySelector('[data-defecto]').click()`);
await quieto();
mira('lanzar un agente con una de antes: también', await pedidas() === 'Faro', await pedidas());
await soltar('Marea');
await llega('Marea');

await ver('Faro');
await montar({ retiene: ['Marea'], falla: 'Marea' });
await pulsar('Marea');
await marcar(HORA);
await quieto();
await soltar('Marea');
await quieto();
mira('si el elegido no se puede leer, el de antes vuelve con lo que se marcó', await titulo() === 'Faro' && (await tareas()).includes('[x] Añadir'), await tareas());

// Sin cambiar de proyecto todo sigue como estaba, también el foco.
await montar({});
await marcar(HORA);
await quieto();
mira('sin cambiar de proyecto, el foco sigue en la casilla', (await tareas()).includes('[ ] Añadir') && await c.evaluar(`document.activeElement === ${fila(HORA)}.querySelector('input')`), await tareas());
await marcar(HORA);
await quieto();
await archivar();
await quieto();
mira('y al archivar pasa a «Archivadas»', await c.evaluar(`document.activeElement === ${NOTAS}.querySelector('[data-foco="archivadas"]')`) && !(await tareas()).includes('Añadir'), await tareas());
if (c.consola.length) console.log(c.consola.join('\n'));
c.cerrar();
process.exit(mal ? 1 : 0);
