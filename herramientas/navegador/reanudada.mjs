// Una conversación recién compactada que se reanuda: el contexto se dice como un mínimo hasta la primera respuesta y los
// archivos de antes salen aparte. Acaba con código 1 si algo va mal.
// node reanudada.mjs <carpeta de trabajo>   (con `lanzar.py falso` y COMPACTADA=1 recién arrancado; ver LEEME.md)
import { readFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const plana = Boolean(process.env.SIN_ESCENA);
const sufijo = plana ? '-plana' : '';
const direccion = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/http:\/\/127\.0\.0\.1:\d+\/\S*#t=[\w-]+/)[0];
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
let mal = 0;
const mira = (que, bien, dato) => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que} · ${dato}`); };
const texto = (selector) => c.evaluar(`(document.querySelector(${JSON.stringify(selector)})?.innerText || '').replace(/\\s*\\n\\s*/g, ' | ')`);
const ARCHIVOS = 'section[aria-label="Archivos"]';
const contexto = () => (plana
  ? texto('[aria-label="En vivo"][role=tabpanel] strong').then(async (cifra) => `${cifra} | ${await c.evaluar(`document.querySelector('[aria-label="En vivo"][role=tabpanel] strong').nextSibling.textContent`)}`)
  : texto('.rotulo-contexto'));

await c.tamano(1500, 950);
await c.ir(plana ? direccion.replace('/#', '/?escena=no#') : direccion);
await c.hasta(`document.querySelectorAll('li[data-id]').length === 1`, 20000, 'la lista de sesiones');
const enLista = await c.evaluar(`(() => { const n = document.querySelector('li[data-id] [title*="tokens"]'); return n && n.title + ' / ' + n.innerText.trim(); })()`);
mira('la lista dice el mínimo, no lo de antes de compactar', /Compactada: 24\.501 tokens .* ≥24k/.test(enLista), enLista);
await c.captura(`${P}/reanudada-cabina${sufijo}.png`);

await c.clic('Reanudar');
await c.hasta(`(document.querySelector('${ARCHIVOS.replaceAll('"', '\\"')}')?.offsetParent) && document.querySelectorAll('${ARCHIVOS.replaceAll('"', '\\"')} li code').length > 0`, 10000, 'archivos');
await c.dormir(2500);
const recien = await contexto();
mira('recién compactada, un mínimo', plana ? /≥24k .*recién compactada/.test(recien) : /≥24k \| compactada/.test(recien), recien);
const antes = await texto(ARCHIVOS);
mira('los archivos de antes, aparte y contados', /2 editados · 2 leídos \| Antes de reanudar.*tests\/test_nuevo\.py \| creado · \d+ d .*sesiones\.py \| editado ×1.*vivo\.py \| leído ×2/.test(antes), antes);
await c.captura(`${P}/reanudada${sufijo}.png`);

await c.teclear('v');
await c.hasta(`[...document.querySelectorAll('${ARCHIVOS.replaceAll('"', '\\"')} li code')].some((n) => n.textContent.endsWith('terminal.py'))`, 15000, 'la sesión trabajando');
await c.dormir(2500);
const ya = await contexto();
mira('con la primera respuesta, la cifra de verdad', plana ? /^84k \| tokens de contexto$/.test(ya) : /^84,2k \| contexto$/.test(ya), ya);
const ahora = await texto(ARCHIVOS);
const [nuevos, viejos] = ahora.split('Antes de reanudar');
mira('lo que vuelve a tocar deja de ser de antes', /sesiones\.py/.test(nuevos) && !/sesiones\.py/.test(viejos) && /test_nuevo\.py/.test(viejos) && /managents\/vivo\.py/.test(viejos), ahora);
await c.captura(`${P}/reanudada-trabajando${sufijo}.png`);
await c.tamano(700, 950);
await c.dormir(1200);
await c.captura(`${P}/reanudada-700${sufijo}.png`);
if (c.consola.length) console.log(c.consola.join('\n'));
c.cerrar();
process.exit(mal ? 1 : 0);
