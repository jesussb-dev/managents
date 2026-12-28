// «En vivo» con el `opencode` de verdad y un modelo de mentira (opencode-modelo.mjs): al reanudar, tras un turno, tras `/new`
// y al recargar la página. Acaba con código 1 si algo va mal.
// node opencode-en-vivo.mjs <carpeta de trabajo> [título de la sesión que se reanuda]   (ver LEEME.md); sin escena, SIN_ESCENA=1
import { readFileSync } from 'node:fs';
import { conectar, escucharFlujo, fotoDeTerminales } from './cdp.mjs';

const P = process.argv[2];
const TITULO = process.argv[3] || 'prueba uno';
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const plana = Boolean(process.env.SIN_ESCENA);
const [, puerto, token] = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/127\.0\.0\.1:(\d+)\/#t=([\w-]+)/);
const direccion = `http://127.0.0.1:${puerto}/${plana ? '?escena=no' : ''}#t=${token}`;
const flujo = escucharFlujo(puerto, token);
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
let mal = 0;
const mira = (que, bien, dato) => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que} · ${dato}`); };
const estado = () => c.evaluar(`(() => {
  const en = (nodo) => (nodo?.innerText || '').replace(/\\s*\\n\\s*/g, ' | ');
  return {
    pestana: en(document.querySelector('#sesiones-abiertas > div')),
    contexto: en(${plana} ? document.querySelector('[role=tabpanel][aria-label="En vivo"] strong').parentElement : document.querySelector('.rotulo-contexto')),
    archivos: en(document.querySelector('section[aria-label="Archivos"]')),
  };
})()`);
// Espera a que se cumpla y lo vuelve a mirar un poco después: tiene que seguir así.
const cuando = async (que, prueba, plazo = 20000) => {
  const fin = Date.now() + plazo;
  let ahora = await estado();
  while (!prueba(ahora) && Date.now() < fin) { await c.dormir(200); ahora = await estado(); }
  await c.dormir(700);
  ahora = await estado();
  mira(que, prueba(ahora), JSON.stringify(ahora));
};
const escribir = async (texto) => { await c.teclear(texto); await c.dormir(900); await c.tecla('Enter', 'Enter', 13, { text: '\r' }); };
const foto = (nombre) => c.captura(`${P}/en-vivo-${nombre}${plana ? '-plana' : ''}.png`);
const deTexto = (id) => flujo.texto(id).replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, '').replace(/\x1b\][^\x07]*\x07/g, '');

await c.tamano(1500, 950);
await c.ir(direccion);
const fila = `[...document.querySelectorAll('li[data-id]')].find((li) => li.innerText.includes(${JSON.stringify(TITULO)}))`;
await c.hasta(`Boolean(${fila})`, 20000, 'la sesión en la lista');
await c.evaluar(`[...${fila}.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Reanudar').click()`);
await cuando('al reanudar, el contexto y los archivos de antes', ({ pestana, contexto, archivos }) => pestana === TITULO && /^41/.test(contexto)
  && /2 editados · 1 leído \| Antes de reanudar.*creada\.md \| creado.*editada\.md \| editado ×1.*leida\.md \| leído/.test(archivos));
const [{ id, sesion }] = await fotoDeTerminales(puerto, token);
await flujo.hasta(() => deTexto(id).length > 1500, 40000, 'la interfaz de OpenCode');
await c.dormir(3000); // aún no atiende al teclado
await foto('reanudada');

await escribir('turno dos');
await cuando('tras un turno, lo nuevo delante de lo de antes', ({ contexto, archivos }) => /^52/.test(contexto)
  && /segunda\.md \| leído · .*Antes de reanudar.*leida\.md/.test(archivos));
await foto('turno');

// Hasta el primer mensaje OpenCode no crea la conversación: En vivo sigue con la de antes.
await escribir('/new');
await c.dormir(2500);
await escribir('turno tres');
await cuando('tras /new, solo lo de la conversación nueva', ({ contexto, archivos }) => /^9/.test(contexto)
  && /0 editados · 1 leído \| tercera\.md \| leído/.test(archivos) && !/Antes de reanudar|segunda/.test(archivos));
const { pestana } = await estado();
mira('la pestaña deja el título de la de antes y lleva el que se ha puesto la nueva', pestana === 'Leer el tercero', pestana);
const [ahora] = await fotoDeTerminales(puerto, token);
mira('la terminal es la de la conversación nueva', ahora.sesion && ahora.sesion !== sesion, `${sesion} → ${ahora.sesion}`);
await foto('nueva');

await c.ir(direccion);
await c.hasta(`Boolean(document.querySelector('section[aria-label="Archivos"]')?.offsetParent)`, 20000, 'la sesión, tras recargar');
await cuando('al recargar, lo mismo', ({ contexto, archivos }) => /^9/.test(contexto) && /tercera\.md/.test(archivos) && !/segunda/.test(archivos));
if (c.consola.length) console.log(c.consola.join('\n'));
c.cerrar();
process.exit(mal ? 1 : 0);
