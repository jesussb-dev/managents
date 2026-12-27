// Los cambios de la rama de un agente: la lista de ficheros y, al abrir cada uno, sus líneas. El diff llega ya
// interpretado (`managents/cambios.py`); aquí solo se pinta, siempre como texto.

import { h } from './md.js';
import { t, plural, cifra } from './idioma.js';

const TIPOS = {
  '+': { clase: 'de-mas', signo: '+' },
  '-': { clase: 'de-menos', signo: '−' },
  ' ': { clase: '', signo: '' },
  '\\': { clase: 'de-nota', signo: '' },
};

const cuentas = (mas, menos) => [
  h('span', { clase: 'text-verde' }, `+${cifra(mas)}`), ' ', h('span', { clase: 'text-coral' }, `−${cifra(menos)}`),
];

// Lo que la persona aprobó, y por dónde va: sale en la tarjeta del agente y sobre los cambios de su rama.
const PASOS = {
  subiendo: { nombre: t('Aprobado: subiendo su rama…'), tono: 'text-violeta' },
  pruebas: { nombre: t('Aprobado: se fusionará cuando pase la CI'), tono: 'text-violeta' },
  fusionando: { nombre: t('Fusionando…'), tono: 'text-violeta' },
  fusionada: { nombre: t('Fusionado'), tono: 'text-verde' },
  fallida: { nombre: t('No se ha fusionado'), tono: 'text-coral' },
};
export const fusionEnCurso = (fusion) => ['subiendo', 'pruebas', 'fusionando'].includes(fusion?.paso);

export function pintarFusion(fusion) {
  const { nombre, tono } = PASOS[fusion.paso] || { nombre: t('No se sabe'), tono: 'text-tinta-3' };
  const linea = (texto) => h('p', { clase: 'mt-0.5 text-xs text-tinta-2 wrap-anywhere' }, texto);
  return h('div', { clase: 'min-w-0', 'data-fusion': fusion.paso },
    h('p', { clase: 'flex flex-wrap items-center gap-x-2 text-xs' },
      h('span', { clase: `font-semibold ${tono}` }, nombre),
      fusion.pr && h('a', {
        clase: 'text-tinta-2 underline decoration-niebla/40 underline-offset-4 hover:text-oro',
        href: fusion.pr.url, target: '_blank', rel: 'noreferrer', 'data-foco': `pr-${fusion.pr.numero}`,
      }, t('PR n.º {numero}', { numero: fusion.pr.numero }))),
    fusion.motivo && linea(fusion.motivo),
    fusion.esperando?.length > 0 && linea(t('Falta: {cuales}.', { cuales: fusion.esperando.join(', ') })),
    fusion.aviso && linea(fusion.aviso));
}

const quePasara = ({ github, ci }) => {
  if (!github) return t('El proyecto no está en GitHub: se mezcla en su carpeta, sin que pase ninguna CI.');
  const pasos = t('Se sube su rama a GitHub, se abre una PR y se fusiona sola cuando pase la CI. Si no pasa, no se fusiona y te aviso.');
  return ci ? pasos : `${pasos} ${t('En su rama no hay flujos de GitHub Actions: si no sale ninguna comprobación, se fusiona sin pruebas.')}`;
};

const APROBAR = 'inline-flex items-center gap-1.5 rounded-lg border border-verde/50 bg-niebla/8 px-3 py-1 text-xs text-tinta transition-colors hover:border-oro hover:text-oro disabled:cursor-wait disabled:opacity-50';
const CANCELAR = 'px-1 text-xs text-tinta-3 underline decoration-niebla/40 underline-offset-4 hover:text-oro';

// `confirmando`, si ya se ha pulsado el botón y falta el sí; `fallo`, por qué no se aceptó al darlo.
function pintarAprobar(aprobar, punta, { confirmando, ocupado, fallo, alPreguntar, alAprobar }) {
  const { puede, porque, estado } = aprobar;
  const yaAprobado = estado?.commit === punta;
  const boton = (foco, texto, accion, clase = APROBAR) => h('button', {
    clase, type: 'button', 'data-foco': foco, disabled: ocupado, on: { click: accion },
  }, texto);
  const nota = (texto) => h('p', { clase: 'text-xs text-tinta-3' }, texto);
  const caja = (...dentro) => h('div', { clase: 'mb-3 grid gap-2 rounded-lg border border-niebla/20 px-3 py-2.5', 'data-aprobar': '' },
    estado && pintarFusion(estado), fallo && h('p', { clase: 'text-xs text-coral', role: 'alert' }, fallo), ...dentro);
  if (!puede) return caja((!estado || estado.paso === 'fallida') && nota(t('No se puede aprobar: {porque}', { porque })));
  if (yaAprobado) return caja(h('div', {}, boton('aprobar', t('Volver a intentarlo'), alAprobar))); // no se le vuelve a preguntar
  if (!confirmando) return caja(h('div', {}, boton('aprobar', t('Aprobar y fusionar'), () => alPreguntar(true))));
  return caja(
    h('p', { clase: 'text-sm text-tinta-2' }, quePasara(aprobar)),
    h('div', { clase: 'flex flex-wrap items-center gap-3' },
      boton('si-aprobar', t('Sí, aprobar'), alAprobar),
      boton('no-aprobar', t('Cancelar'), () => alPreguntar(false), CANCELAR)));
}

export function resumenDeCambios({ rama, base, commits, ficheros }) {
  if (!base) return rama || '';
  const suma = (cual) => ficheros.reduce((total, fichero) => total + (fichero[cual] || 0), 0);
  return [
    rama ? t('{rama}, desde {base}', { rama, base: base.slice(0, 8) }) : t('Desde {base}', { base: base.slice(0, 8) }),
    plural(commits, t('commit'), t('commits')),
    `${plural(ficheros.length, t('fichero'), t('ficheros'))} (+${cifra(suma('mas'))} −${cifra(suma('menos'))})`,
  ].join(' · ');
}

function lineas({ trozos, notas, recortado }) {
  const nota = (texto) => h('p', { clase: 'px-3 py-2 text-xs text-tinta-2' }, texto);
  return [
    ...notas.map(nota),
    ...trozos.map((trozo, indice) => h('div', { clase: 'trozo' },
      (indice > 0 || trozo.cabecera) && h('p', { clase: 'cabecera' }, `@@ ${trozo.cabecera}`),
      trozo.lineas.map(([tipo, antes, ahora, texto]) => h('div', { clase: `linea ${TIPOS[tipo].clase}` },
        h('span', { clase: 'numero' }, antes ?? ''), h('span', { clase: 'numero' }, ahora ?? ''),
        h('span', { clase: 'signo' }, TIPOS[tipo].signo), h('span', { clase: 'codigo' }, texto || '\n'))))),
    ...(recortado ? [nota(t('Es demasiado largo para enseñarlo entero: aquí falta una parte.'))] : []),
  ];
}

function filaDeFichero(fichero, indice, { leer, abiertos }) {
  const cuerpo = h('div', { clase: 'diff' });
  const fila = h('details', { clase: 'cambio', 'data-ruta': fichero.ruta },
    h('summary', { 'data-foco': `cambio-${indice}` },
      h('span', { clase: 'min-w-0 flex-1 font-mono wrap-anywhere' }, fichero.nombre),
      h('span', { clase: 'flex-none text-xs font-semibold tabular-nums' },
        fichero.mas === null ? h('span', { clase: 'text-tinta-3' }, t('binario')) : cuentas(fichero.mas, fichero.menos))),
    cuerpo);
  let pedido = false;
  const cargar = async () => {
    if (pedido) return;
    pedido = true;
    const leido = leer(fichero.ruta);
    if (!(leido instanceof Promise)) { // ya se tenía: en su sitio desde el principio, sin que baile lo de debajo
      cuerpo.replaceChildren(...lineas(leido));
      return;
    }
    cuerpo.replaceChildren(h('p', { clase: 'px-3 py-2 text-xs text-tinta-3' }, t('Leyendo…')));
    try {
      cuerpo.replaceChildren(...lineas(await leido));
    } catch (error) {
      pedido = false; // al volver a abrirlo se pide otra vez
      cuerpo.replaceChildren(h('p', { clase: 'px-3 py-2 text-xs text-coral' }, error.message));
    }
  };
  fila.addEventListener('toggle', () => {
    if (!fila.open) {
      abiertos.delete(fichero.ruta);
      return;
    }
    abiertos.add(fichero.ruta);
    cargar();
  });
  fila.open = abiertos.has(fichero.ruta);
  if (fila.open) cargar();
  return fila;
}

// Con `datos.aprobar`, arriba va si se puede aprobar o por dónde va (`pintarAprobar`).
// `leer(ruta)` da las líneas de un fichero, o la promesa si hay que pedirlas; `abiertos`, las rutas de los que se están leyendo.
export function pintarCambios(datos, opciones) {
  const nota = (texto) => h('p', { clase: 'mb-3 text-sm text-tinta-2' }, texto);
  const notas = [
    datos.aviso,
    !datos.aviso && !datos.commits && t('El agente no dejó ningún commit en su rama.'),
    datos.commits > 0 && !datos.ficheros.length && t('Sus commits no cambian ningún fichero.'),
    datos.sin_commit > 0 && t('Ficheros que dejó sin commit en su worktree: {cuantos}. Aquí no salen.', { cuantos: datos.sin_commit }),
    datos.posteriores > 0 && t('Commits de la rama de después de su sesión: {cuantos}. No son suyos y aquí no salen.', { cuantos: datos.posteriores }),
  ].filter(Boolean);
  return [...(datos.aprobar ? [pintarAprobar(datos.aprobar, datos.punta, opciones)] : []), ...notas.map(nota), ...datos.ficheros.map((fichero, indice) => filaDeFichero(fichero, indice, opciones))];
}
