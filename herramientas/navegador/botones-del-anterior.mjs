// Mientras se lee el proyecto recién elegido siguen a la vista los botones del anterior: lo que manda cada uno va al suyo, y
// lo que contesta el servidor no se pinta en otro. Servicios, agentes, sesiones, registros e informes: los dos proyectos
// tienen los mismos, con los mismos identificadores. Los pone el guion en la página y ninguna orden llega al servidor.
// node botones-del-anterior.mjs <carpeta de trabajo>   (con la demostración y cualquier Chrome; ver LEEME.md)
// Acaba con código 1 si algo va mal.
import { readFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const [P] = process.argv.slice(2);
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const direccion = readFileSync(`${P}/demo.log`, 'utf8').match(/http:\/\/127\.0\.0\.1:\d+\/\S*#t=[\w-]+/)[0];
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.tamano(1440, 900);

// `retiene`: lo que se queda parado hasta `soltar('…')`: la lectura de un proyecto («Marea»), la de sus servicios
// («servicios de Marea») o las respuestas a las órdenes («orden»). `falla`: el proyecto que da error. `pedidas`: lo pedido
// con los botones, con su proyecto.
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  window.montaje = { retiene: [], falla: null };
  window.pedidas = [];
  window.parar = () => arrancados.clear();
  const deVerdad = window.fetch;
  let retenidas = [];
  window.retenida = (que) => retenidas.some((una) => una.que === que);
  window.soltar = (que) => {
    window.montaje.retiene = window.montaje.retiene.filter((una) => una !== que);
    for (const una of retenidas) if (una.que === que) una.seguir();
    retenidas = retenidas.filter((una) => una.que !== que);
  };
  const paso = (que) => window.montaje.retiene.includes(que) && new Promise((seguir) => { retenidas.push({ que, seguir }); });
  const json = (datos, status = 200) => new Response(JSON.stringify(datos), { status, headers: { 'Content-Type': 'application/json' } });
  const arrancados = new Set();
  const servicios = (de) => [{ id: 'web', nombre: 'Web de ' + de, estado: arrancados.has(de) ? 'arrancando' : 'parado', tipo: 'unidad', puerto: null, contenedores: [], detalle: '' }];
  const agente = (de, mas) => ({ auto: true, vivo: false, adjuntable: true, sesion: 'x', estado: 'terminado', herramienta: 'claude-code', ...mas, tarea: mas.id + ' de ' + de });
  const agentes = (de) => [
    agente(de, { id: 'acabado' }), agente(de, { id: 'vivo', vivo: true, estado: 'esperando' }),
    agente(de, { id: 'fallido', fusion: { paso: 'fallida', commit: 'abc', motivo: 'no' } }),
  ];
  window.fetch = async (ruta, opciones, ...resto) => {
    const { pathname, searchParams } = new URL(ruta, location.href);
    const que = pathname.replace('/api/', '');
    if (opciones?.body) {
      const cuerpo = JSON.parse(opciones.body);
      if (!['servicio', 'agente', 'sesion', 'borrar'].includes(que)) return deVerdad(ruta, opciones, ...resto);
      window.pedidas.push({ que, ...cuerpo });
      await paso('orden');
      if (que === 'servicio') { arrancados.add(cuerpo.proyecto); return json({ servicios: servicios(cuerpo.proyecto) }); }
      if (que === 'agente' && cuerpo.accion !== 'adjuntar') return json({ agentes: agentes(cuerpo.proyecto), conservado: 'x' });
      return que === 'borrar' ? json({}) : json({ error: 'no se abre' }, 400);
    }
    const nombre = searchParams.get('nombre');
    if (['registro', 'informe', 'cambios', 'agente'].includes(que)) {
      window.pedidas.push({ que, proyecto: nombre, ...Object.fromEntries(searchParams) });
      return json({ registro: 'registro de ' + nombre, informe: 'informe de ' + nombre, estado: 'conservado' });
    }
    if (que === 'servicios') { await paso('servicios de ' + nombre); return json({ servicios: servicios(nombre) }); }
    if (que === 'agentes') { await paso('agentes de ' + nombre); return json({ agentes: agentes(nombre), tope: 30 }); }
    if (que !== 'proyecto') return deVerdad(ruta, opciones, ...resto);
    const datos = await (await deVerdad(ruta, opciones, ...resto)).json();
    await paso(nombre);
    if (nombre === window.montaje.falla) throw new TypeError('sin red');
    datos.servicios = 1;
    datos.informes = [{ fichero: 'uno.md', tarea: 'Guardado de ' + nombre, estado: 'terminado', conservado: '1/12', registro: true }];
    for (const sesion of datos.sesiones) sesion.borrable = true;
    return json(datos);
  };
})()` });
await c.ir(direccion);
await c.hasta(`document.querySelector('h1')`, 20000, 'la cabina');

let mal = 0;
const mira = (que, bien, dato = '') => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que}${dato === '' ? '' : ` · ${dato}`}`); };
const elegir = (nombre) => c.evaluar(`[...document.querySelectorAll('#proyectos button')].find((b) => b.textContent.trim().startsWith('${nombre}')).click()`);
const montar = (cambios) => c.evaluar(`Object.assign(window.montaje, { retiene: [], falla: null }, ${JSON.stringify(cambios)})`);
const soltar = (que) => c.evaluar(`window.soltar('${que}')`);
const retenida = (que) => c.hasta(`window.retenida('${que}')`, 15000, `que se pida: ${que}`);
const llega = (nombre) => c.hasta(`document.querySelector('h1')?.textContent === '${nombre}'`, 15000, nombre);
const foco = (cual) => `document.querySelector('[data-foco="${cual}"]')`;
// Lo que se ve: el bloque de los agentes, sin ninguno, se oculta con lo que tenía dentro.
const tarjeta = (cual) => `[${foco(cual)}].map((boton) => (boton?.offsetParent ? boton.closest('li').textContent : ''))[0]`;
const [SERVICIO, AGENTE] = [tarjeta('registro-web'), tarjeta('registro-acabado')];
const completo = (nombre) => c.hasta(`(${SERVICIO}).includes('Web de ${nombre}') && (${AGENTE}).includes('de ${nombre}')`, 15000, `los servicios y los agentes de ${nombre}`);
const ver = async (nombre) => {
  await montar({});
  await c.evaluar(`window.parar()`);
  await elegir(nombre);
  await llega(nombre);
  await completo(nombre);
  await c.hasta(`${foco('arrancar-web')}`, 15000, 'el servicio parado');
};
// Pulsar por el texto o por su `data-foco`, entre lo que se ve.
const pulsar = (cual, donde = 'document') => c.evaluar(`(() => {
  const boton = [...${donde}.querySelectorAll('button')].find((b) => b.offsetParent !== null && (b.dataset.foco === ${JSON.stringify(cual)} || b.textContent.trim() === ${JSON.stringify(cual)} || b.title === ${JSON.stringify(cual)}));
  if (!boton) throw new Error('No hay nada que pulsar: ' + ${JSON.stringify(cual)});
  boton.click();
})()`);
const LISTA = `document.querySelector('li[data-id]').parentElement`;
const VENTANA = `document.querySelector('dialog[open]')`;

// Cada botón, pulsado con el anterior a la vista y el elegido en camino.
const BOTONES = {
  'arrancar un servicio': ['servicio', () => pulsar('arrancar-web')],
  'el registro de un servicio': ['registro', () => pulsar('registro-web')],
  'adjuntar un agente': ['agente', () => pulsar('adjuntar-acabado')],
  'adjuntarlo en una terminal': ['agente', () => pulsar('adjuntar-fuera-acabado')],
  'el registro de un agente': ['agente', () => pulsar('registro-acabado')],
  'su informe': ['informe', () => pulsar('informe-acabado')],
  'parar un agente': ['agente', () => pulsar('parar-vivo')],
  conservarlo: ['agente', () => pulsar('conservar-acabado')],
  borrarlo: ['agente', async () => { await pulsar('pedir-borrar-acabado'); await pulsar('borrar-acabado'); }],
  'ponerle nombre': ['agente', async () => { await pulsar('nombrar-acabado'); await pulsar('Guardar', VENTANA); }],
  'volver a fusionarlo': ['agente', () => pulsar('reintentar-fallido')],
  'un informe guardado': ['informe', async () => { await pulsar('informes-guardados'); await c.evaluar(`${VENTANA}.querySelector('ul button').click()`); }],
  'una sesión nueva': ['sesion', () => pulsar('Nueva sesión')],
  'una sesión nueva fuera': ['sesion', () => pulsar('Abrir en Konsole')],
  'reanudar una sesión': ['sesion', () => pulsar('Reanudar', LISTA)],
  'reanudarla fuera': ['sesion', () => pulsar('Reanudar en Konsole', LISTA)],
  'borrar una conversación': ['borrar', async () => { await pulsar('Borrar esta conversación', LISTA); await pulsar('Borrar', LISTA); }],
};
for (const [que, [ruta, hacer]] of Object.entries(BOTONES)) {
  await ver('Faro');
  await montar({ retiene: ['Marea'] });
  await elegir('Marea');
  await retenida('Marea');
  await c.evaluar(`window.pedidas = []`);
  const estorbo = await hacer().then(() => '', (error) => error.message.split('\n')[0]);
  await c.dormir(150);
  const pedidas = await c.evaluar(`window.pedidas`);
  mira(`${que}: va a su proyecto`, !estorbo && pedidas.length > 0 && pedidas.every((una) => una.que === ruta && una.proyecto === 'Faro'), pedidas.map((una) => `${una.que} ${una.accion || ''} → ${una.proyecto}`).join(', ') || estorbo || 'no se ha pedido nada');
  await soltar('Marea');
  await llega('Marea');
  const abierta = await c.evaluar(`${VENTANA}?.textContent || ''`);
  if (abierta) mira('  y al llegar el elegido no se queda abierta su ventana', false, abierta.slice(0, 60));
  await c.evaluar(`${VENTANA}?.close()`);
  await completo('Marea');
}

// Lo que contesta el servidor. Se mira nada más llegar el elegido, antes de que se sepan los suyos.
const deQuien = () => c.evaluar(`[${SERVICIO}, ${AGENTE}].map((texto) => texto.match(/de (Faro|Marea)/)?.[1] || '').join()`);
await ver('Faro');
await montar({ retiene: ['Marea', 'servicios de Marea', 'agentes de Marea'] });
await elegir('Marea');
await c.evaluar(`window.pedidas = []`);
await pulsar('arrancar-web');
await c.hasta(`(${SERVICIO}).includes('Arrancando')`, 5000, 'que se vea arrancando').catch(() => {});
mira('la respuesta se ve mientras sigue a la vista el suyo', (await c.evaluar(SERVICIO)).includes('Arrancando'), await c.evaluar(SERVICIO));
await soltar('Marea');
await llega('Marea');
mira('el elegido no hereda los servicios ni los agentes del anterior', await deQuien() === ',', await deQuien());

// Vuelta al de la orden: ya es el elegido, pero se ve aún el otro.
await ver('Faro');
await montar({ retiene: ['orden'] });
await pulsar('arrancar-web');
await pulsar('conservar-acabado');
await elegir('Marea');
await llega('Marea');
await completo('Marea');
await montar({ retiene: ['Faro', 'orden', 'servicios de Marea', 'agentes de Marea'] }); // la consulta siguiente lo taparía
await elegir('Faro');
await retenida('Faro');
await soltar('orden');
await c.dormir(300);
mira('volver al de la orden antes de que conteste: no se pinta en el que aún se ve', await deQuien() === 'Marea,Marea', await deQuien());
await soltar('Faro');
await llega('Faro');
await completo('Faro');

await montar({ retiene: ['Marea'], falla: 'Marea' });
await elegir('Marea');
await retenida('Marea');
await soltar('Marea');
await c.hasta(`!document.getElementById('aviso').hidden`, 5000, 'el aviso');
mira('si el elegido no se puede leer, el de antes sigue con lo suyo', await deQuien() === 'Faro,Faro', await deQuien());

const errores = c.consola.filter((linea) => linea.startsWith('[excepción]'));
mira('sin excepciones en la página', errores.length === 0, errores.join(' '));
c.cerrar();
process.exit(mal ? 1 : 0);
