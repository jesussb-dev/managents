import { readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

// Una tarea se ve entera: su texto aunque la nota lo parta, y lo que lleva debajo; también archivada y al buscar.
// Y «Por dónde seguir», igual: con la lista y el código que lleva dentro, o solo con una lista.
// Con el ManAgents de `lanzar.py falso`, al que le cambia las notas de la bóveda desechable. Código 1 si algo va mal.
const P = process.argv[2]; // carpeta de trabajo: registros de ManAgents y capturas
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const PUERTO = 8791;
const token = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/#t=([\w-]+)/)[1];
const NOTA = `${P}/datos-falso/Boveda/Proyectos/ManAgents/Tareas.md`;
writeFileSync(NOTA, `# Tareas — ManAgents

## Desarrollo

- [x] Una tarea larga: el editor la partió
  en dos líneas → \`cola.py\` · \`sacar\`

  - Primera nota, con \`código\`
    - más adentro
  - [enlace](https://example.com/)

  \`\`\`
  una_orden_muy_larga --con-muchas-opciones ${'--y-otra '.repeat(30)}
  \`\`\`
- [ ] Madre
  - nota de la madre <b>sin pintar</b>
  - [ ] Hija
    - nota de la hija
- [ ] Sin nada debajo
- [ ] Nombrar un \`<!--\` no esconde nada <!-- esto sí -->
  - ni \`<!--\` aquí
- [ ] La última, con \`-->\`
`);
const seguir = (paso) => writeFileSync(NOTA.replace('Tareas.md', 'Bitacora.md'), `# Bitácora — ManAgents

## 2026-12-20 · Una sesión

- Hecho: algo
- Seguir por:${paso}
- Rama y commit: \`main\`
`);
seguir(` el paso
  de siempre
  - primero, \`cola.py\`
    - más hondo
  - después

  \`\`\`
  otra_orden_muy_larga ${'--y-otra '.repeat(30)}
  \`\`\``);
let mal = 0;
const exigir = (bien, que) => { if (!bien) mal += 1; console.log(`${bien ? 'bien' : 'MAL '} ${que}`); };

const c = await conectar(9333);
await c.tamano(1500, 950);
await c.ir(`http://127.0.0.1:${PUERTO}/#t=${token}`);
const filas = `[...document.querySelectorAll('section[aria-label="Notas del proyecto"] li.tarea')]`;
await c.hasta(`${filas}.length === 6`, 20000, 'las tareas');
const leer = (nodo) => c.evaluar(`(${nodo})?.innerText.replace(/\\s*\\n\\s*/g, ' | ') ?? ''`);

const larga = await leer(`${filas}[0]`);
exigir(larga.includes('el editor la partió en dos líneas') && larga.includes('cola.py · sacar'), `su texto entero: ${larga.slice(0, 90)}`);
exigir(['Primera nota, con código', 'más adentro', 'enlace', 'una_orden_muy_larga'].every((parte) => larga.includes(parte)), 'lo que lleva debajo');
const madre = await leer(`${filas}[1]`);
exigir(madre.includes('nota de la madre <b>sin pintar</b>') && !madre.includes('hija'), `la madre, solo lo suyo: ${madre}`);
exigir((await leer(`${filas}[2]`)).includes('nota de la hija'), 'la hija, lo suyo');
exigir(await c.evaluar(`!${filas}[3].querySelector('.debajo')`), 'sin nada debajo no queda hueco');
const nombra = await leer(`${filas}[4]`);
exigir(nombra.includes('Nombrar un <!-- no esconde nada') && nombra.includes('ni <!-- aquí') && !nombra.includes('esto sí'), `la que nombra un comentario: ${nombra}`);
exigir((await leer(`${filas}[5]`)).includes('La última, con -->'), 'y la de debajo');
const tarjeta = `[...document.querySelectorAll('h2')].find((h) => h.textContent === 'Por dónde seguir')?.parentElement`;
const paso = await leer(tarjeta);
exigir(['el paso de siempre |', 'primero, cola.py | más hondo | después', 'otra_orden_muy_larga'].every((parte) => paso.includes(parte)) && !paso.includes('Rama y commit'), `«Por dónde seguir», entero: ${paso.slice(0, 110)}`);
for (const ancho of [1500, 820, 390]) {
  await c.tamano(ancho, 950);
  await c.dormir(400);
  const sobra = await c.evaluar(`Math.max(document.documentElement.scrollWidth - innerWidth, ...[...${filas}, ${tarjeta}].map((f) => f.scrollWidth - f.clientWidth))`);
  exigir(sobra <= 0, `a ${ancho} px nada se sale (${sobra})`);
  await c.evaluar(`${filas}[0].scrollIntoView({ block: 'start' })`);
  await c.dormir(200);
  await c.captura(`${P}/detalle-${ancho}.png`);
  await c.evaluar(`${tarjeta}.scrollIntoView({ block: 'center' })`);
  await c.dormir(200);
  await c.captura(`${P}/seguir-${ancho}.png`);
}
await c.tamano(1500, 950);
seguir('\n  - solo una lista\n  - y otra cosa');
await c.evaluar('location.reload()');
await c.hasta(`(${tarjeta})?.innerText.includes('solo una lista')`, 20000, '«Por dónde seguir» con solo una lista');
exigir(await c.evaluar(`${tarjeta}.querySelectorAll('.debajo li').length === 2 && !${tarjeta}.querySelector(':scope > p')`), 'solo una lista: sin hueco para un texto que no hay');
await c.captura(`${P}/seguir-lista.png`);
await c.clic('Bitácora');
const campo = `document.querySelector('section[aria-label="Notas del proyecto"] dl')`;
await c.hasta(campo, 5000, 'la bitácora');
exigir(await c.evaluar(`[...${campo}.querySelectorAll('dd li')].map((li) => li.textContent).join() === 'solo una lista,y otra cosa'`), `en la bitácora, su lista: ${await leer(campo)}`);
await c.clic('section[aria-label="Notas del proyecto"] [role="tab"]'); // «Tareas» lleva la cuenta en su texto
await c.hasta(`${filas}.length === 6`, 20000, 'las tareas otra vez');

await c.evaluar(`${filas}[1].querySelector('.debajo li').click()`);
await c.dormir(400);
exigir(readFileSync(NOTA, 'utf8').includes('- [ ] Madre'), 'pulsar en lo de debajo no marca la tarea');

await c.evaluar(`(() => { const b = document.getElementById('buscar'); b.focus(); })()`);
await c.teclear('más adentro');
await c.hasta(`${filas}.length === 1`, 5000, 'una encontrada');
exigir((await leer(`${filas}[0]`)).includes('más adentro'), 'se encuentra por lo que lleva debajo');
await c.tecla('Escape', 'Escape', 27);
await c.hasta(`${filas}.length === 6`, 5000, 'todas otra vez');

await c.evaluar(`document.querySelector('section[aria-label="Notas del proyecto"] button.archivar').click()`);
await c.hasta(`${filas}.length === 5`, 8000, 'archivada');
await c.evaluar(`document.querySelector('section[aria-label="Notas del proyecto"] [data-foco="archivadas"]').click()`);
await c.hasta(`document.querySelector('dialog[open] ul.filas .debajo')`, 8000, 'la archivada con lo suyo');
await c.dormir(500);
const archivada = await leer(`document.querySelector('dialog[open] ul.filas')`);
exigir(archivada.includes('la partió en dos líneas') && archivada.includes('más adentro') && !archivada.includes('madre'), `en «Archivadas»: ${archivada.slice(0, 130)}`);
await c.captura(`${P}/detalle-archivadas.png`);
exigir(!c.consola.length, `consola del navegador: ${c.consola.join(' ¦ ') || 'sin mensajes'}`);
c.cerrar();
process.exit(mal ? 1 : 0);
