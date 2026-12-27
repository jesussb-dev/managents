// La barra de desplazamiento de una fila de la cabecera. Es propia porque la del navegador ocupa alto, y al salir movería
// las fichas, y porque según el navegador y el escritorio se esconde: aquí tiene que verse que hay más.
// Va en el hueco de debajo de la fila y solo sirve para el ratón o el dedo; el teclado ya mueve la fila con el foco.

import { h } from './md.js';

const HUECO = 2; // entre la fila y su barra
const MINIMA = 32; // lo más corta que puede quedar el asa

export function ponerBarra(fila) {
  const asa = h('span', { clase: 'asa' });
  const carril = h('div', { clase: 'carril', 'data-carril': fila.id, 'aria-hidden': 'true', hidden: true }, asa);
  fila.parentElement.append(carril);

  const medir = () => {
    const ancho = fila.clientWidth;
    const tope = fila.scrollWidth - ancho;
    const largo = Math.max(MINIMA, (ancho * ancho) / fila.scrollWidth);
    return { ancho, tope, largo, recorrido: ancho - largo };
  };

  function pintar() {
    const { ancho, tope, largo, recorrido } = medir();
    carril.hidden = !fila.offsetParent || tope <= 1;
    if (carril.hidden) return;
    carril.style.left = `${fila.offsetLeft}px`;
    carril.style.top = `${fila.offsetTop + fila.offsetHeight + HUECO}px`;
    carril.style.width = `${ancho}px`;
    asa.style.width = `${largo}px`;
    asa.style.transform = `translateX(${(fila.scrollLeft / tope) * recorrido}px)`;
  }

  let cogida = null; // en qué punto del asa se ha cogido
  const llevar = (suceso) => {
    const { tope, recorrido } = medir();
    fila.scrollLeft = ((suceso.clientX - carril.getBoundingClientRect().left - cogida) / recorrido) * tope;
  };
  carril.addEventListener('pointerdown', (suceso) => {
    if (suceso.button !== 0) return;
    suceso.preventDefault(); // que el teclado siga donde estaba
    const suya = asa.getBoundingClientRect();
    const dentro = suceso.clientX >= suya.left && suceso.clientX <= suya.right;
    cogida = dentro ? suceso.clientX - suya.left : suya.width / 2;
    carril.setPointerCapture(suceso.pointerId);
    carril.classList.add('cogido');
    llevar(suceso);
  });
  carril.addEventListener('pointermove', (suceso) => { if (cogida !== null) llevar(suceso); });
  carril.addEventListener('lostpointercapture', () => { cogida = null; carril.classList.remove('cogido'); });

  fila.addEventListener('scroll', pintar, { passive: true });
  // La cabecera también: al cambiar otra pieza, la fila puede moverse sin cambiar de tamaño.
  const tamanos = new ResizeObserver(pintar);
  tamanos.observe(fila);
  tamanos.observe(fila.parentElement);
  new MutationObserver(pintar).observe(fila, { childList: true, subtree: true, characterData: true, attributes: true });
  document.fonts.ready.then(pintar);
}
