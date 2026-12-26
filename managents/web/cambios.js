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
  return [...notas.map(nota), ...datos.ficheros.map((fichero, indice) => filaDeFichero(fichero, indice, opciones))];
}
