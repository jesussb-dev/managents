import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

// Los cambios de la rama de un agente, junto a su informe: abrir ficheros, que lo abierto siga abierto si la rama
// avanza, los anchos, conservar, borrar la rama y volver a verlos. Con el agente de mentira y una rama de verdad:
//   AGENTE_DE_MENTIRA=1 CON_CAMBIOS=1 RUTA_DEL_PROYECTO=<carpeta>/repo python3 lanzar.py falso 8791 <carpeta>/datos-falso \
//     > <carpeta>/managents-falso.log       (<carpeta>/repo no puede existir: lo crea él)
// Uso: node cambios-agente.mjs <carpeta> [puerto de ManAgents] [puerto de Chrome]
const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const PUERTO = Number(process.argv[3] || 8791);
const SALIDA = process.env.CAPTURAS || P;
const REPO = `${P}/repo`;
const WORKTREE = `${REPO}/.claude/worktrees/auto-anadir-la-prueba-de-la-cola`;
const token = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/#t=([\w-]+)/)[1];
const comprobar = (cierto, que) => {
  if (!cierto) throw new Error(`No se cumple: ${que}`);
  console.log(`✓ ${que}`);
};
const git = (...orden) => execFileSync('git', ['-C', ...orden], {
  env: { ...process.env, GIT_AUTHOR_NAME: 'Demo', GIT_AUTHOR_EMAIL: 'demo@example.com', GIT_COMMITTER_NAME: 'Demo', GIT_COMMITTER_EMAIL: 'demo@example.com' },
});
const VENTANA = `document.querySelector('dialog[open]')`;
const FILAS = `[...document.querySelectorAll('dialog[open] details')]`;
const texto = (de = VENTANA) => `(${de}?.innerText || '')`;

const c = await conectar(Number(process.argv[4] || 9333));
await c.tamano(1500, 950);
await c.ir('about:blank');
await c.dormir(300);
c.consola.length = 0; // lo de la página que hubiera antes, con su ManAgents ya parado
await c.ir(`http://127.0.0.1:${PUERTO}/?escena=no#t=${token}`);
await c.hasta(`!!document.querySelector('[data-foco="informe-cb35fa6e"]')`, 20000, 'el agente de mentira');

// 1. Del informe a los cambios: el primer fichero, abierto
await c.clic('[data-foco="informe-cb35fa6e"]');
await c.hasta(`${texto()}.includes('Lo que mide ManAgents')`, 10000, 'informe');
comprobar((await c.evaluar(texto())).includes('notas viejas.md → notas.md'), 'el informe enseña el renombrado con sus dos nombres');
await c.captura(`${SALIDA}/cambios-1-informe.png`);
await c.evaluar(`document.querySelector('[data-foco="nav-cambios"]').focus()`);
await c.clic('[data-foco="nav-cambios"]');
await c.hasta(`${FILAS}[0]?.innerText.includes('if not cola')`, 10000, 'el primer fichero abierto');
comprobar(await c.evaluar(`document.activeElement.dataset.foco`) === 'nav-cambios', 'el teclado sigue en «Cambios»');
const pie = await c.evaluar(`${VENTANA}.querySelector('p').innerText`);
comprobar(/desde [0-9a-f]{8} · 1 commit · 5 ficheros \(\+2\.?50\d −1\)/.test(pie), `el pie resume la rama: ${pie}`);
comprobar(JSON.stringify(await c.evaluar(`${FILAS}.map((f) => f.open)`)) === '[true,false,false,false,false]', 'solo el primero está abierto');
comprobar((await c.evaluar(texto())).includes('sin commit en su worktree: 1'), 'dice cuántos ficheros dejó sin commit');
comprobar(await c.evaluar(`!${VENTANA}.querySelector('.diff b') && ${texto()}.includes('<b>el primero</b>')`), 'el código se pinta como texto');
await c.captura(`${SALIDA}/cambios-2-lista.png`);

// 2. Los demás se abren al pulsarlos
const abrir = async (nombre, espera) => {
  await c.evaluar(`${FILAS}.find((f) => f.innerText.includes(${JSON.stringify(nombre)})).querySelector('summary').click()`);
  await c.hasta(`${FILAS}.find((f) => f.innerText.includes(${JSON.stringify(nombre)})).innerText.includes(${JSON.stringify(espera)})`, 10000, `${nombre}: ${espera}`);
  comprobar(true, `${nombre}: ${espera}`);
};
await abrir('icono.png', 'Git lo trata como binario');
await abrir('notas viejas.md → notas.md', 'Cambia de nombre.');
await abrir('prueba_canción.py', 'import unittest');
const antes = Date.now();
await abrir('largo.txt', 'aquí falta una parte');
console.log(`· 2000 líneas, abiertas en ${Date.now() - antes} ms`);
await c.evaluar(`${FILAS}.find((f) => f.innerText.includes('largo.txt')).querySelector('summary').click()`);

// 3. Alguien añade un commit con la ventana abierta: se dice, y lo abierto no se cierra ni se mueve
const altura = `Math.round(${FILAS}[0].getBoundingClientRect().top)`;
await c.evaluar(`${VENTANA}.lastElementChild.scrollTop = 120`);
const alturaDeAntes = await c.evaluar(altura);
writeFileSync(`${WORKTREE}/cola.py`, 'otra cosa\n');
git(WORKTREE, 'commit', '-q', '-am', 'De otro');
await c.hasta(`${texto()}.includes('de después de su sesión: 1')`, 15000, 'el commit posterior se dice');
await c.hasta(`${FILAS}[0].innerText.includes('if not cola')`, 5000, 'sus líneas siguen');
comprobar(JSON.stringify(await c.evaluar(`${FILAS}.map((f) => f.open)`)) === '[true,true,false,true,true]', 'lo abierto sigue abierto, y lo cerrado, cerrado');
const alturaDeAhora = await c.evaluar(altura);
comprobar(Math.abs(alturaDeAhora - alturaDeAntes) <= 1, `no se mueve lo que se lee (${alturaDeAntes} → ${alturaDeAhora})`);

// 4. Los anchos
for (const ancho of [1500, 700, 420]) {
  await c.tamano(ancho, 950);
  await c.dormir(300);
  const sobra = await c.evaluar(`(() => { const caja = ${VENTANA}.lastElementChild; return [caja.scrollWidth - caja.clientWidth, document.documentElement.scrollWidth - innerWidth]; })()`);
  comprobar(sobra[0] <= 0 && sobra[1] <= 0, `a ${ancho} px nada se sale por la derecha`);
  await c.captura(`${SALIDA}/cambios-3-${ancho}.png`);
}
await c.tamano(1500, 950);
await c.evaluar(`${VENTANA}.close()`);

// 5. Conservar, borrar la rama y volver a verlos desde los guardados
await c.clic('[data-foco="conservar-cb35fa6e"]');
await c.hasta(`!!document.querySelector('[data-foco="informes-guardados"]')`, 10000, 'conservado');
git(REPO, 'worktree', 'remove', '--force', WORKTREE);
git(REPO, 'branch', '-q', '-D', 'worktree-auto-anadir-la-prueba-de-la-cola');
await c.clic('[data-foco="informes-guardados"]');
await c.hasta(`${texto()}.includes('Conservado el')`, 10000, 'lista de guardados');
await c.clic('dialog[open] li button');
await c.hasta(`${texto()}.includes('Lo que mide ManAgents')`, 10000, 'informe guardado');
await c.clic('[data-foco="nav-cambios"]');
await c.hasta(`${FILAS}[0]?.innerText.includes('if not cola')`, 10000, 'los cambios con la rama borrada');
comprobar(true, 'conservado, se ven con la rama borrada');
comprobar((await c.evaluar(`[...${VENTANA}.querySelectorAll('[data-foco^="nav-"]')].map((b) => b.innerText.trim()).join()`)) === 'Informes guardados,Informe,Cambios,Registro', 'los cuatro botones de un guardado');
await c.captura(`${SALIDA}/cambios-4-guardado.png`);
await c.clic('[data-foco="nav-registro"]');
await c.hasta(`${texto()}.includes('Hecho: la cola tiene su prueba.')`, 10000, 'su registro');
await c.clic('[data-foco="nav-informe"]');
await c.hasta(`${texto()}.includes('Lo que mide ManAgents')`, 10000, 'y de vuelta al informe');
const errores = c.consola.filter((linea) => /^\[(error|excepción)/.test(linea));
comprobar(!errores.length, `sin errores en la consola ${errores.join(' ¦ ')}`);
process.exit(0);
