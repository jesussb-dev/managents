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
const cuantas = { servicios: 0, registro: 0, aMedias: 0, aMediasALaVez: 0 };
const contesta = (datos, status = 200) => new Response(JSON.stringify(datos), { status });
const colgada = (signal) => new Promise((_, rechazar) => signal?.addEventListener('abort', () => rechazar(signal.reason)));
const servicio = (de, id) => ({ id, nombre: `${id} de ${de}`, tipo: 'compose', puerto: null, contenedores: [], detalle: `vuelta ${cuantas.servicios}`, estado: 'en_marcha' });

globalThis.fetch = async (ruta, { signal } = {}) => {
  const { pathname, searchParams } = new URL(ruta, 'http://localhost');
  const nombre = searchParams.get('nombre');
  if (pathname === '/api/proyectos') return contesta({ proyectos: ['Uno', 'Dos'].map((uno) => ({ nombre: uno, tiene_ficha: true, etiquetas: [] })), aviso_contexto: 150000, carpeta: '/' });
  if (pathname === '/api/proyecto') return contesta({ nombre, ruta: `/${nombre}`, existe: false, tiene_ficha: true, estado: '', resumen: '', ficha: '', servicios: 2, tareas: [], sesiones: [], planetas: [], bitacora: [], informes: [], herramientas: [], aviso_sesiones: [], archivadas: 0 });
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
const pulsar = (foco) => {
  const boton = document.body.querySelector(`[data-foco="${foco}"]`);
  assert.ok(boton, `no está el botón «${foco}»`);
  boton.click();
};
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

const PRUEBAS = {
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
process.exit(0);
