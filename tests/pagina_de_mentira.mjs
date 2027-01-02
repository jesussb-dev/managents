// La página de verdad (`app.js`) en node, para probar lo que pregunta y lo que pinta sin navegador. Lo justo del documento
// para que arranque; la escena y las terminales no se cargan, y el servidor y los relojes los pone la prueba.
// node pagina_de_mentira.mjs <carpeta de la web> <prueba>   (las lanza `test_pagina.py`; código 1 si algo no sale)
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [WEB, CUAL] = process.argv.slice(2);

// ---------- El documento ----------

class Suelto extends EventTarget {
  constructor(etiqueta = '', texto = '') {
    super();
    const nada = () => {};
    Object.assign(this, {
      tagName: etiqueta.toUpperCase(), nodeName: etiqueta.toUpperCase(), texto, hijos: [], padre: null, atributos: {}, dataset: {}, style: {}, hidden: false,
      className: '', scrollTop: 0, scrollHeight: 0, clientHeight: 0,
      classList: { add: nada, remove: nada, toggle: nada, contains: () => false },
    });
  }

  append(...nuevos) {
    for (const nuevo of nuevos.map((uno) => (uno instanceof Suelto ? uno : new Suelto('', String(uno))))) {
      nuevo.remove();
      nuevo.padre = this;
      this.hijos.push(nuevo);
    }
  }
  remove() {
    if (this.padre) this.padre.hijos = this.padre.hijos.filter((uno) => uno !== this);
    this.padre = null;
  }
  replaceChildren(...nuevos) {
    for (const hijo of [...this.hijos]) hijo.remove();
    this.texto = '';
    this.append(...nuevos);
  }
  setAttribute(clave, valor) {
    this.atributos[clave] = String(valor);
    if (clave === 'hidden') this.hidden = true;
    if (clave.startsWith('data-')) this.dataset[clave.slice(5).replace(/-(\w)/g, (_, letra) => letra.toUpperCase())] = String(valor);
  }
  get textContent() { return this.texto + this.hijos.map((uno) => uno.textContent).join(''); }
  set textContent(texto) { this.replaceChildren(); this.texto = String(texto); }
  get visible() { return this.hidden ? '' : this.texto + this.hijos.map((uno) => uno.visible).join(' '); }
  get todos() { return this.hijos.flatMap((uno) => [uno, ...uno.todos]); }
  get parentElement() { return this.padre; }
  get firstElementChild() { return this.hijos[0] ?? null; }
  get lastElementChild() { return this.hijos.at(-1) ?? null; }
  get isConnected() { return this === document.body || Boolean(this.padre?.isConnected); }
  contains(otro) { return this === otro || this.todos.includes(otro); }
  // Solo `[data-algo]` y `[data-algo="valor"]`; con lo demás, no hay ninguno.
  querySelectorAll(cual) {
    const [, dato, valor] = cual.match(/^\[data-([a-z]+)(?:="(.*)")?\]$/) || [];
    return dato ? this.todos.filter((uno) => (valor === undefined ? dato in uno.dataset : uno.dataset[dato] === valor)) : [];
  }
  querySelector(cual) { return this.querySelectorAll(cual)[0] ?? null; }
  getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
  focus() {}
  scrollIntoView() {}
  click() { this.dispatchEvent(new Event('click')); }
  showModal() { this.open = true; }
  close() {
    this.open = false;
    setImmediate(() => this.dispatchEvent(new Event('close'))); // como en el navegador, el suceso llega un poco después
  }
}

const porId = {};
const document = Object.assign(new Suelto('document'), {
  body: new Suelto('body'),
  documentElement: new Suelto('html'),
  activeElement: null,
  fonts: { ready: new Promise(() => {}) },
  hasFocus: () => true,
  createElement: (etiqueta) => new Suelto(etiqueta),
  createElementNS: (_, etiqueta) => new Suelto(etiqueta),
  createTextNode: (texto) => new Suelto('', texto),
  createDocumentFragment: () => new Suelto('fragmento'),
  querySelectorAll: (cual) => document.body.querySelectorAll(cual),
  getElementById(id) {
    if (!porId[id]) {
      porId[id] = new Suelto('div');
      porId[id].append(new Suelto('span'), new Suelto('span'));
      document.body.append(porId[id]);
    }
    return porId[id];
  },
});
class Mirador { observe() {} disconnect() {} }
const dePega = {
  document, window: globalThis, Node: Suelto, ResizeObserver: Mirador, MutationObserver: Mirador, IntersectionObserver: Mirador,
  location: { hash: '#t=llave', pathname: '/', search: '' }, history: { replaceState() {} },
  sessionStorage: { getItem: () => null, setItem() {} }, localStorage: { getItem: () => null, setItem() {} },
  matchMedia: () => ({ matches: true, addEventListener() {} }), scrollTo() {}, addEventListener() {},
};
for (const [nombre, value] of Object.entries(dePega)) Object.defineProperty(globalThis, nombre, { value, configurable: true, writable: true });

// Lo que no hace falta: la escena y las terminales. Los textos los compone el servidor; vacíos, salen en español.
const MODULOS = {
  'escena.js': "export const crearEscena = () => null; export const colorDeProyecto = () => '#fff';",
  'terminal.js': 'export const tamanoDelHueco = () => "24,80";',
  'sesion.js': `export const crearModoSesion = () => ({ listo: Promise.resolve(), abiertas: () => [], planetasAbiertos: () => new Map(), viendo: () => null, salir() {}, anotarTareas() {}, buscar() {},
    vista: document.createElement('div'), pestanas: document.createElement('div') });`,
  'textos.js': "export const IDIOMA = 'es', IDIOMAS = { es: 'Español' }, REGION = 'es-ES', TEXTOS = {}, CAMPOS_DE_BITACORA = {}, ENCARGOS = ['Encargo:'];",
};
registerHooks({
  resolve: (nombre, contexto, seguir) => (MODULOS[nombre.replace('./', '')] ? { url: `mentira:${nombre.replace('./', '')}`, shortCircuit: true } : seguir(nombre, contexto)),
  load: (url, contexto, seguir) => (url.startsWith('mentira:') ? { format: 'module', source: MODULOS[url.slice(8)], shortCircuit: true } : seguir(url, contexto)),
});

// ---------- El servidor y los relojes: cien veces más deprisa ----------

const DEPRISA = 100;
const esperar = globalThis.setTimeout;
const tope = AbortSignal.timeout.bind(AbortSignal);
globalThis.setTimeout = (hacer, ms, ...mas) => esperar(hacer, ms / DEPRISA, ...mas);
globalThis.setInterval = () => 0;
AbortSignal.timeout = (ms) => tope(ms / DEPRISA);
esperar(() => { console.error('la prueba no acaba'); process.exit(1); }, 20000);

// Lo que contesta el registro de cada servicio: un texto, `COLGADO`, un `Error` o lo que devuelva una función.
const COLGADO = Symbol('no contesta');
const registros = {};
const cuantas = { servicios: 0, registro: 0, aMedias: 0, aMediasALaVez: 0, agentes: 0, proyecto: 0, ordenes: 0, archivadas: 0 };
// Lo mismo para una orden o para las archivadas: `COLGADO`, un `Error`, los datos o una función. Y lo que hay en el servidor.
let alPreguntarPorAgentes = ''; // el aviso que se veía en la última consulta
const montaje = { orden: {}, archivadas: { archivadas: [] }, estado: 'en_marcha', agentes: [], tareas: [], proyectos: null, cambios: null };
const sinTope = []; // lo que se ha pedido sin nada que lo corte si no contesta
const segun = async (como, signal) => {
  const dicho = typeof como === 'function' ? await como(signal) : como;
  if (dicho === COLGADO) return colgada(signal);
  return dicho instanceof Error ? contesta({ error: dicho.message }, 500) : contesta(dicho);
};
const contesta = (datos, status = 200) => new Response(JSON.stringify(datos), { status });
const colgada = (signal) => new Promise((_, rechazar) => signal?.addEventListener('abort', () => rechazar(signal.reason)));
const servicio = (de, id) => ({ id, nombre: `${id} de ${de}`, tipo: 'compose', puerto: null, contenedores: [], detalle: `vuelta ${cuantas.servicios}`, estado: montaje.estado });

globalThis.fetch = async (ruta, { signal, body } = {}) => {
  const { pathname, searchParams } = new URL(ruta, 'http://localhost');
  const nombre = searchParams.get('nombre');
  if (!signal) sinTope.push(pathname);
  if (pathname === '/api/proyectos' && montaje.proyectos) return segun(montaje.proyectos, signal);
  if (pathname === '/api/cambios') return segun(montaje.cambios, signal);
  if (pathname === '/api/proyectos') return contesta({ proyectos: ['Uno', 'Dos'].map((uno) => ({ nombre: uno, tiene_ficha: true, etiquetas: [] })), aviso_contexto: 150000, carpeta: '/' });
  if (body) {
    cuantas.ordenes += 1;
    return segun(montaje.orden, signal);
  }
  if (pathname === '/api/archivadas') {
    cuantas.archivadas += 1;
    return segun(montaje.archivadas, signal);
  }
  if (pathname === '/api/agentes') {
    cuantas.agentes += 1;
    alPreguntarPorAgentes = aviso();
    if (montaje.agentes === COLGADO) return colgada(signal);
    return contesta({ agentes: montaje.agentes, fallos: [], tope: 30, modelos: [{ id: null, nombre: 'el de siempre', nota: '', defecto: true }] });
  }
  if (pathname === '/api/proyecto') cuantas.proyecto += 1;
  if (pathname === '/api/proyecto') return contesta({ nombre, ruta: `/${nombre}`, existe: true, tiene_ficha: true, estado: '', resumen: '', ficha: '', servicios: 2, tareas: montaje.tareas, sesiones: [], planetas: [], bitacora: [], informes: [], herramientas: [], aviso_sesiones: [], archivadas: 1 });
  if (pathname === '/api/coste') return contesta({ proyectos: {} });
  if (pathname === '/api/servicios') {
    cuantas.servicios += 1;
    return contesta({ servicios: [servicio(nombre, 'web'), servicio(nombre, 'base')] });
  }
  if (pathname !== '/api/registro') return contesta({}, 404);
  cuantas.registro += 1;
  cuantas.aMedias += 1;
  cuantas.aMediasALaVez = Math.max(cuantas.aMediasALaVez, cuantas.aMedias);
  try {
    const como = registros[`${nombre}/${searchParams.get('servicio')}`];
    const dicho = typeof como === 'function' ? await como(signal) : como;
    if (dicho === COLGADO) return await colgada(signal);
    return dicho instanceof Error ? contesta({ error: dicho.message }, 500) : contesta({ registro: dicho });
  } finally {
    cuantas.aMedias -= 1;
  }
};

// ---------- Mirar y pulsar ----------

const ventana = () => document.body.hijos.find((uno) => uno.atributos['aria-labelledby'] === 'titulo-registro');
const leido = () => (ventana().open ? ventana().visible : '');
const elBoton = (foco) => document.body.querySelector(`[data-foco="${foco}"]`);
const pulsar = (foco) => {
  assert.ok(elBoton(foco), `no está el botón «${foco}»`);
  elBoton(foco).click();
};
const desactivado = (foco) => 'disabled' in elBoton(foco).atributos;
const aviso = () => { const caja = document.getElementById('aviso'); return caja.hidden ? '' : caja.textContent; };
const hasta = async (que, cumple, plazo = 3000) => {
  for (const fin = Date.now() + plazo; !cumple(); await new Promise((seguir) => esperar(seguir, 5))) {
    assert.ok(Date.now() < fin, `no llega: ${que}. Ventana: «${leido()}». Aviso: «${document.getElementById("aviso").textContent}». Consultas: ${JSON.stringify(cuantas)}`);
  }
};
const masVueltas = async (cuantasMas) => {
  const antes = cuantas.servicios;
  await hasta(`que se vuelva a preguntar por los servicios ${cuantasMas} veces`, () => cuantas.servicios >= antes + cuantasMas);
};
const NO_RESPONDE = /ManAgents no responde/;

const sinTopes = () => { AbortSignal.timeout = () => new AbortController().signal; }; // que no sea el tope quien lo arregle

// Ni dice que ha fallado ni que se ha hecho: no se sabe.
const NO_SE_SABE = (nombre) => new RegExp(`no ha contestado a la orden sobre «${nombre}».*puede haberla cumplido`);
const agente = (mas) => ({
  id: 'a1', nombre: 'el agente', tarea: 'la tarea', auto: true, vivo: false, estado: 'terminado', sesion: 'x', herramienta: 'claude-code', adjuntable: true,
  conservado: false, desde: '', rama: 'r', rama_de_su_tarea: null, fusion: null, ...mas,
});
const conAgente = async (mas) => {
  montaje.agentes = [agente(mas)];
  await hasta('el agente', () => elBoton(`registro-${montaje.agentes[0].id}`));
};
const abrirArchivadas = async () => {
  const antes = cuantas.archivadas;
  pulsar('archivadas');
  await hasta('la consulta de las archivadas', () => cuantas.archivadas > antes);
  assert.match(leido(), /Leyendo/);
};
const unRato = () => new Promise((seguir) => { esperar(seguir, 60); });

const tarea = (mas) => ({
  linea: 3, texto: 'La tarea', primera: 'La tarea', debajo: '', ambito: '', hecha: false, auto: false, revisar: false, rama: 'agente/la-tarea', informe: null, borrador: null, ...mas,
});
const conTareas = async (...tareas) => {
  montaje.tareas = tareas;
  const antes = cuantas.proyecto;
  document.getElementById('actualizar').click();
  await hasta('que se vuelva a leer el proyecto', () => cuantas.proyecto > antes);
  await unRato();
};
const quitarAviso = () => { document.getElementById('aviso').hidden = true; };

const PRUEBAS = {
  async 'lanzar un agente'() {
    await conTareas(tarea({ auto: true }));
    montaje.orden = COLGADO;
    montaje.agentes = COLGADO; // que la lista no conteste antes de mirar el botón
    pulsar('agente-3');
    document.body.querySelector('[data-defecto="true"]').click();
    assert.match(elBoton('agente-3').visible, /Lanzando/);
    await hasta('que lo diga', () => NO_SE_SABE('La tarea').test(aviso()), 6000);
    // Puede estar en marcha: no se ofrece otro hasta ver la lista, y se pregunta ya.
    assert.doesNotMatch(elBoton('agente-3').visible, /Lanzando/);
    assert.ok(desactivado('agente-3'), 'se ofrece otro sin saber si ya hay uno');
    assert.match(alPreguntarPorAgentes, NO_SE_SABE('La tarea'), 'no se pregunta cómo está');
    // Al recuperarse contesta la lista antes de acabar de lanzarlo: que aún no salga no dice que no lo haya.
    const suyo = [agente({ rama_de_su_tarea: 'agente/la-tarea', vivo: true, estado: 'trabajando' })];
    const masListas = async (n) => { const antes = cuantas.agentes; await hasta(`${n} listas más`, () => cuantas.agentes >= antes + n); };
    montaje.agentes = [];
    await masListas(2);
    assert.ok(desactivado('agente-3'), 'se ofrece otro con una sola lista sin él');
    montaje.agentes = suyo;
    const vueltas = cuantas.servicios;
    await hasta('que salga el que se lanzó', () => !elBoton('agente-3'));
    assert.ok(cuantas.servicios - vueltas <= 3, 'tarda en preguntar');
    assert.equal(cuantas.ordenes, 1, 'se repite sola');
    // Y si no llegó a lanzarse, se vuelve a ofrecer.
    montaje.agentes = [];
    await hasta('el botón otra vez', () => elBoton('agente-3') && !desactivado('agente-3'), 6000);
    montaje.agentes = COLGADO;
    pulsar('agente-3');
    document.body.querySelector('[data-defecto="true"]').click();
    await hasta('la segunda sin respuesta', () => !/Lanzando/.test(elBoton('agente-3').visible), 6000);
    montaje.agentes = [];
    await hasta('que se ofrezca al saber que no hay ninguno', () => !desactivado('agente-3'));
  },
  async 'reintentar la fusión'() {
    await conAgente({ fusion: { paso: 'fallida', commit: 'abc', motivo: 'no pudo' } });
    montaje.orden = COLGADO;
    await masVueltas(2); // a medio camino entre dos consultas: que no toque preguntar justo al acabar
    pulsar('reintentar-a1');
    assert.ok(desactivado('reintentar-a1'));
    await hasta('que lo diga', () => NO_SE_SABE('el agente').test(aviso()), 6000);
    assert.ok(!desactivado('reintentar-a1'));
    assert.match(alPreguntarPorAgentes, NO_SE_SABE('el agente'), 'no se pregunta cómo está');
    assert.equal(cuantas.ordenes, 1, 'se repite sola');
  },
  async 'aprobar los cambios'() {
    const cambios = (fusion) => ({
      rama: 'r', base: 'aaaaaaaaaa', punta: 'bbbbbbbbbb', commits: 1, ficheros: [], sin_commit: 0, posteriores: 0, aviso: '',
      aprobar: { proyecto: 'Uno', id: 'a1', puede: !fusion, porque: '', estado: fusion, github: false, ci: false },
    });
    await conAgente({});
    montaje.cambios = cambios(null);
    pulsar('informe-a1');
    pulsar('nav-cambios');
    await hasta('los cambios', () => elBoton('aprobar'));
    pulsar('aprobar');
    await hasta('la confirmación', () => elBoton('si-aprobar'));
    montaje.orden = COLGADO;
    montaje.cambios = COLGADO; // no contesta a nada: lo que se ve tiene que ponerlo la página
    pulsar('si-aprobar');
    await hasta('que lo diga en la ventana', () => NO_SE_SABE('el agente').test(leido()), 6000);
    assert.ok(!desactivado('aprobar'), 'el botón no vuelve');
    montaje.cambios = cambios({ paso: 'pruebas', commit: 'bbbbbbbbbb', esperando: [] }); // la había cumplido
    await hasta('que se vea aprobado', () => !elBoton('aprobar'), 6000);
    assert.doesNotMatch(leido(), /puede haberla cumplido/, 'ya se sabe');
    assert.equal(cuantas.ordenes, 1, 'se repite sola');
  },
  async 'leer el proyecto'() {
    montaje.proyectos = COLGADO;
    document.getElementById('actualizar').click();
    await hasta('que lo diga', () => NO_RESPONDE.test(aviso()), 1000);
  },
  async 'marcar una tarea'() {
    await conTareas(tarea());
    const casilla = () => document.body.querySelector('[data-linea="3"]');
    montaje.orden = COLGADO;
    montaje.proyectos = COLGADO;
    casilla().checked = true;
    casilla().dispatchEvent(new Event('change'));
    assert.equal(casilla().disabled, true);
    await hasta('que lo diga', () => NO_SE_SABE('La tarea').test(aviso()), 6000);
    assert.deepEqual([casilla().disabled, casilla().checked], [false, false], 'la casilla no vuelve');
  },
  async 'orden a un servicio'() {
    montaje.orden = COLGADO;
    pulsar('parar-web');
    assert.ok(desactivado('parar-web'));
    montaje.estado = 'parado'; // el servidor la ha cumplido, aunque no conteste
    await hasta('que lo diga', () => NO_SE_SABE('web de Uno').test(aviso()));
    await hasta('el estado de ahora', () => elBoton('arrancar-web'));
    assert.ok(!desactivado('arrancar-web'));
    assert.equal(cuantas.ordenes, 1, 'se repite sola');
  },
  async 'por qué paró un agente'() {
    const laFila = (id) => {
      let nodo = elBoton(`registro-${id}`);
      while (nodo.tagName !== 'LI') nodo = nodo.padre;
      return nodo.textContent;
    };
    const CAUSA = /tope|panel|fallo|consta/;
    const DONDE = { true: 'Cómo acabó y lo que hizo están en su informe.', false: 'Lo que dejó dicho está en el registro.' };
    for (const auto of [true, false]) {
      for (const [paro, dice] of [
        ['tope', 'La paró el tope de tiempo. '], ['panel', 'La pararon desde el panel. '], ['fallo', 'Se paró sola por un fallo. '],
        ['nadie', 'No consta por qué se paró. '], ['no consta', 'No consta por qué se paró. '],
        ['otra cosa', ''], [undefined, ''], // de un servidor más nuevo, y de uno de antes
      ]) {
        const id = `p-${auto}-${paro}`;
        await conAgente({ id, auto, paro, estado: 'parado' });
        const fila = laFila(id);
        assert.ok(fila.includes(dice + DONDE[auto]), `${paro}: ${fila}`);
        if (!dice) assert.doesNotMatch(fila, CAUSA);
      }
    }
    await conAgente({ id: 'acabado', estado: 'terminado', paro: 'tope' }); // ya había acabado su turno
    assert.doesNotMatch(laFila('acabado'), CAUSA);
  },
  async 'orden a un agente'() {
    const casos = [
      ['parar', { vivo: true, estado: 'trabajando' }, { estado: 'parado' }],
      ['dejar', { fusion: { paso: 'pruebas', commit: 'abc', esperando: [] } }, { fusion: { paso: 'fallida', commit: 'abc', motivo: 'dejado' } }],
      ['conservar', {}, { conservado: true }],
      ['borrar', { conservado: true }, null],
    ];
    for (const [accion, antes, despues] of casos) {
      document.getElementById('aviso').hidden = true;
      await conAgente(antes);
      await hasta(`el botón «${accion}»`, () => elBoton(accion === 'borrar' ? 'pedir-borrar-a1' : `${accion}-a1`));
      montaje.orden = COLGADO;
      if (accion === 'borrar') pulsar('pedir-borrar-a1');
      pulsar(`${accion}-a1`);
      assert.ok(desactivado('adjuntar-a1'));
      await hasta('que lo diga', () => NO_SE_SABE('el agente').test(aviso()), 6000);
      assert.ok(!desactivado('adjuntar-a1'), `«${accion}» deja los botones desactivados`);
      // Sin ningún agente en marcha solo se pregunta de vez en cuando: ahora se pregunta ya.
      assert.match(alPreguntarPorAgentes, NO_SE_SABE('el agente'), `tras «${accion}» no se pregunta cómo está`);
      const deProyecto = cuantas.proyecto;
      // El servidor acaba después: conservar y borrar cambian también las notas del proyecto, y se vuelven a leer.
      await masVueltas(1);
      montaje.agentes = despues ? [agente({ ...antes, vivo: false, ...despues })] : [];
      if (['conservar', 'borrar'].includes(accion)) await hasta('que se vuelva a leer el proyecto', () => cuantas.proyecto > deProyecto);
      else await hasta('cómo queda', () => !elBoton(`${accion}-a1`));
    }
    assert.equal(cuantas.ordenes, casos.length, 'se repite alguna sola');
  },
  async 'conservar se nota sin respuesta'() {
    sinTopes();
    await conAgente({});
    montaje.orden = COLGADO;
    pulsar('conservar-a1');
    const antes = cuantas.proyecto;
    montaje.agentes = [agente({ conservado: true })];
    await hasta('que se vuelva a leer el proyecto', () => cuantas.proyecto > antes);
    await masVueltas(6);
    assert.equal(cuantas.proyecto, antes + 1, 'se lee más de una vez');
    // Y con respuesta, también una sola.
    await conAgente({ id: 'a2' });
    const luego = cuantas.proyecto;
    montaje.agentes = [agente({ id: 'a2', conservado: true })];
    montaje.orden = { agentes: montaje.agentes, conservado: 'Informes/x.md' };
    pulsar('conservar-a2');
    await hasta('que se conserve', () => /Informe y registro conservados/.test(aviso()));
    await masVueltas(6);
    assert.equal(cuantas.proyecto, luego + 1, 'con respuesta se lee más de una vez');
  },
  // Lo que puede llevarle al servidor cuando todo contesta justo antes de su tope: `servicios.py` y `agentes.py`.
  async 'una orden lenta'() {
    const alCabo = (segundos, datos) => (signal) => new Promise((seguir, rechazar) => {
      signal?.addEventListener('abort', () => rechazar(signal.reason));
      esperar(() => seguir(datos), (segundos * 1000) / DEPRISA);
    });
    montaje.orden = alCabo(46, { servicios: [servicio('Uno', 'web')], pendiente: false });
    pulsar('parar-web');
    await hasta('la respuesta', () => aviso());
    assert.match(aviso(), /se está parando/);
    document.getElementById('aviso').hidden = true;
    await conAgente({ vivo: true, estado: 'esperando' });
    montaje.orden = alCabo(150, { agentes: [agente({ estado: 'parado' })] });
    pulsar('parar-a1');
    await hasta('la respuesta', () => aviso(), 6000);
    assert.match(aviso(), /Sesión parada/);
  },
  async 'una orden que falla'() {
    montaje.orden = new Error('No se pudo parar «web»: lo dice docker');
    pulsar('parar-web');
    await hasta('el motivo del servidor', () => aviso());
    assert.equal(aviso(), 'No se pudo parar «web»: lo dice docker');
  },
  async 'archivadas sin respuesta'() {
    montaje.archivadas = COLGADO;
    await abrirArchivadas();
    await hasta('que lo diga', () => NO_RESPONDE.test(aviso()));
    assert.ok(!ventana().open, 'se queda abierta en «Leyendo…»');
    montaje.archivadas = { archivadas: [{ texto: 'la de ayer', fecha: '2026-01-01', debajo: '' }] };
    pulsar('archivadas');
    await hasta('las archivadas', () => /la de ayer/.test(leido()));
  },
  async 'archivadas que llegan tarde'() {
    sinTopes();
    registros['Uno/base'] = 'lo de base';
    const TARDE = { archivadas: [{ texto: 'lo archivado, tarde', fecha: '2026-01-01', debajo: '' }] };
    // Lo que hay cuando llega: nada, el registro de un servicio o las archivadas otra vez.
    const luego = {
      nada: async () => {},
      registro: async () => { pulsar('registro-base'); await hasta('el registro', () => /lo de base/.test(leido())); },
      archivadas: async () => { montaje.archivadas = { archivadas: [{ texto: 'las de ahora', fecha: '2026-01-02', debajo: '' }] }; pulsar('archivadas'); await hasta('las de ahora', () => /las de ahora/.test(leido())); },
    };
    for (const cerrando of [true, false]) {
      for (const [que, abrir] of Object.entries(luego)) {
        if (!cerrando && que === 'nada') continue;
        for (const como of [TARDE, new Error('un fallo tardío')]) {
          let soltar;
          montaje.archivadas = () => new Promise((seguir) => { soltar = () => seguir(como); }); // no hace caso al corte
          await abrirArchivadas();
          if (cerrando) { ventana().close(); await unRato(); }
          await abrir();
          const antes = [ventana().open, que === 'registro' ? /lo de base/.test(leido()) : leido()];
          soltar();
          await unRato();
          assert.deepEqual([ventana().open, que === 'registro' ? /lo de base/.test(leido()) : leido()], antes, `${que}, cerrando: ${cerrando}`);
          assert.doesNotMatch(ventana().textContent, /tarde/);
          assert.equal(aviso(), '', 'avisa de lo que ya no se mira');
          ventana().close();
          await unRato();
        }
      }
    }
  },
  async 'cerrar corta las archivadas'() {
    sinTopes();
    let cortada = false;
    montaje.archivadas = (signal) => { signal?.addEventListener('abort', () => { cortada = true; }); return COLGADO; };
    await abrirArchivadas();
    ventana().close();
    await hasta('que se corte', () => cortada);
    await unRato();
    assert.equal(aviso(), '');
  },
  async 'colgado no para la vigilancia'() {
    sinTopes();
    registros['Uno/web'] = COLGADO;
    pulsar('registro-web');
    await hasta('la consulta del registro', () => cuantas.registro > 0);
    await masVueltas(4);
    assert.equal(cuantas.aMediasALaVez, 1, 'se acumulan consultas a medias');
  },
  async 'lo dice y se recupera'() {
    registros['Uno/web'] = COLGADO;
    pulsar('registro-web');
    await hasta('que lo diga', () => NO_RESPONDE.test(leido()));
    assert.doesNotMatch(leido(), /Leyendo/);
    registros['Uno/web'] = 'primera línea';
    await hasta('el registro', () => /primera línea/.test(leido()));
    assert.doesNotMatch(leido(), NO_RESPONDE);
    // Ya leído, lo que había se queda.
    for (const [como, motivo] of [[COLGADO, NO_RESPONDE], [new Error('docker se ha roto'), /docker se ha roto/]]) {
      registros['Uno/web'] = como;
      await hasta('que diga el motivo', () => motivo.test(leido()));
      assert.match(leido(), /Esto es lo último que se supo\./);
      assert.match(leido(), /primera línea/);
      registros['Uno/web'] = 'primera línea'; // el mismo texto: el aviso se quita igual
      await hasta('que se quite', () => !motivo.test(leido()));
      assert.match(leido(), /primera línea/);
    }
    assert.equal(cuantas.aMediasALaVez, 1, 'se acumulan consultas a medias');
  },
  async 'cerrar y abrir otro'() {
    let soltar;
    registros['Uno/web'] = () => new Promise((seguir) => { soltar = () => seguir('lo de web, tarde'); }); // no hace caso al corte
    registros['Uno/base'] = 'lo de base';
    pulsar('registro-web');
    await hasta('la consulta del registro', () => soltar);
    await masVueltas(1);
    ventana().close();
    await masVueltas(2);
    pulsar('registro-base');
    await hasta('el otro registro', () => /lo de base/.test(leido()));
    sinTopes();
    registros['Uno/base'] = COLGADO; // para que la consulta siguiente no tape lo que se hubiera pintado de más
    await hasta('las dos a medias', () => cuantas.aMedias === 2);
    soltar();
    await masVueltas(2);
    assert.match(leido(), /lo de base/);
    assert.doesNotMatch(leido(), /tarde/);
  },
  async 'cerrar la corta'() {
    sinTopes();
    registros['Uno/web'] = COLGADO;
    for (let vez = 1; vez <= 8; vez += 1) { // el navegador solo deja seis a la vez: la siguiente dejaría sin sitio a las demás
      pulsar('registro-web');
      await hasta('la consulta del registro', () => cuantas.registro >= vez);
      ventana().close();
      await hasta('que se corte', () => cuantas.aMedias === 0);
    }
  },
  async 'cambiar de proyecto'() {
    sinTopes();
    registros['Uno/web'] = COLGADO;
    registros['Dos/web'] = 'lo de Dos';
    pulsar('registro-web');
    await hasta('la consulta del registro', () => cuantas.registro > 0);
    const ficha = document.getElementById('proyectos').todos.find((uno) => uno.nodeName === 'BUTTON' && /Dos/.test(uno.textContent));
    ficha.click();
    await hasta('el otro proyecto', () => document.getElementById('principal').todos.some((uno) => uno.nodeName === 'H1' && uno.textContent === 'Dos'));
    await hasta('que se cierre y se corte', () => !ventana().open && cuantas.aMedias === 0);
    await masVueltas(2);
    pulsar('registro-web');
    await hasta('su registro', () => /lo de Dos/.test(leido()));
  },
};

await import(pathToFileURL(join(WEB, 'app.js')));
await hasta('los servicios', () => document.body.querySelector('[data-foco="registro-web"]'));
await PRUEBAS[CUAL]();
assert.deepEqual(sinTope, [], 'se pide algo sin tope');
process.exit(0);
