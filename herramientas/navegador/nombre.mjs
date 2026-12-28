// Ponerle nombre a una sesión y a un agente: la ventana, la pestaña, la lista, un `/clear`, recargar y quitárselo. Y el que
// ponen la propia sesión y el propio agente, que queda por debajo del de la persona.
// Acaba con código 1 si algo va mal.
// node nombre.mjs <carpeta de trabajo>   (con el `claude` de mentira y AGENTE_DE_MENTIRA=1, recién arrancado; ver LEEME.md)
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const direccion = readFileSync(`${P}/managents-falso.log`, 'utf8').match(/http:\/\/127\.0\.0\.1:\d+\/\S*#t=[\w-]+/)[0];
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
let mal = 0;
const mira = (que, bien, dato) => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que} · ${dato}`); };
const NOMBRE = 'La portada <b>nueva</b>'; // con marcas: tiene que salir tal cual
const texto = (selector) => c.evaluar(`(document.querySelector(${JSON.stringify(selector)})?.innerText || '').replace(/\\s*\\n\\s*/g, ' | ')`);
const lapiz = `[...document.querySelectorAll('section[aria-label="Sesión"] button[aria-label="Ponerle nombre"]')].find((b) => b.offsetParent)`;
const pestana = () => texto('#sesiones-abiertas > div');
const intro = () => c.tecla('Enter', 'Enter', 13, { text: '\r' });
const cerrada = () => c.hasta(`!document.querySelector('dialog[open]')`, 5000, 'la ventana cerrada');
const hastaPestana = (como) => c.hasta(`document.querySelector('#sesiones-abiertas > div')?.innerText.trim() ${como}`, 5000, `la pestaña ${como}`);
const enLaCabina = async () => { await c.clic('Cabina'); await c.dormir(1800); };

await c.tamano(1500, 950);
await c.ir(direccion);
const fila = `[...document.querySelectorAll('li[data-id]')].find((li) => li.innerText.includes('Sesión de mentira'))`;
await c.hasta(`Boolean(${fila})`, 20000, 'la sesión en la lista');
await c.evaluar(`[...${fila}.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Reanudar').click()`);
await c.hasta(`Boolean(${lapiz})`, 10000, 'el lápiz de la cabecera');
await c.dormir(1200);

// Escape no cambia nada; con el nombre de ahora ya seleccionado, lo que se escribe lo sustituye.
await c.evaluar(`${lapiz}.click()`);
await c.teclear('Esto no');
await c.tecla('Escape', 'Escape', 27);
await cerrada();
mira('cancelar no cambia nada', await pestana() === 'Sesión de mentira', await pestana());
await c.evaluar(`${lapiz}.click()`);
mira('empieza con el título de ahora', await c.evaluar(`document.querySelector('dialog[open] input').value`) === 'Sesión de mentira', await texto('dialog[open]'));
await c.teclear(NOMBRE);
await c.captura(`${P}/nombre-ventana.png`);
await intro();
await cerrada();
await hastaPestana(`=== ${JSON.stringify(NOMBRE)}`);
mira('la pestaña y la cabecera lo llevan', await texto('section[aria-label="Sesión"] h2') === NOMBRE, await pestana());
await c.captura(`${P}/nombre-sesion.png`);
await enLaCabina();
const lista = await texto('section[aria-label="Sesiones"]');
mira('la lista también, y ya no sale el de antes', lista.includes(NOMBRE) && !lista.includes('Sesión de mentira'), lista.slice(0, 160));

// Con `/clear` la conversación es otra y el nombre sigue; al quitárselo no vuelve el título de la de antes.
await c.clic('Volver');
await c.dormir(1000);
await c.teclear('c');
await c.dormir(2500);
mira('tras /clear sigue el nombre', await pestana() === NOMBRE, await pestana());
await c.ir(direccion);
await c.hasta(`Boolean(${lapiz})`, 20000, 'la sesión, tras recargar');
mira('al recargar sigue', await pestana() === NOMBRE, await pestana());
await enLaCabina();

// El agente: su tarjeta enseña el nombre y, debajo, su tarea.
const tarjeta = () => texto('li:has([data-foco="nombrar-cb35fa6e"])');
await c.hasta(`Boolean(document.querySelector('[data-foco="nombrar-cb35fa6e"]'))`, 15000, 'la tarjeta del agente');
await c.clic('[data-foco="nombrar-cb35fa6e"]');
await c.teclear('Colas');
await intro();
await cerrada();
await c.dormir(500);
mira('la tarjeta del agente: nombre y tarea', /^Colas \| Añadir la prueba de la cola/.test(await tarjeta()), await tarjeta());
await c.captura(`${P}/nombre-agente.png`);
// El que se pone él: lo que deja `nombrar.py` junto a sus afirmaciones.
const suyos = `${P}/datos-falso/datos/agentes`;
const suyo = readdirSync(suyos).find((uno) => uno.endsWith('.afirmaciones.json')).replace(/json$/, 'nombre');
writeFileSync(`${suyos}/${suyo}`, 'Probar la cola');
await c.clic('[data-foco="nombrar-cb35fa6e"]');
await c.tecla('Backspace', 'Backspace', 8);
await intro();
await cerrada();
await c.dormir(500);
mira('sin el de la persona, el que se pone el agente', /^Probar la cola \| Añadir la prueba de la cola/.test(await tarjeta()), await tarjeta());

await c.clic('#ir-a-sesiones');
await c.hasta(`Boolean(${lapiz})`, 10000, 'el lápiz de la cabecera');
await c.tamano(400, 850);
await c.dormir(900);
const desborda = await c.evaluar(`(() => { const s = document.querySelector('section[aria-label="Sesión"] header'); return s.scrollWidth - s.clientWidth; })()`);
mira('a 400 px la cabecera de la terminal no se sale', desborda <= 0, `${desborda} px`);
await c.captura(`${P}/nombre-400.png`);
await c.evaluar(`${lapiz}.click()`);
await c.tecla('Backspace', 'Backspace', 8);
await intro();
await cerrada();
await hastaPestana(`!== ${JSON.stringify(NOMBRE)}`);
mira('vacío, vuelve el automático de la conversación nueva', /^ManAgents · \d{4}-\d\d-\d\d$/.test(await pestana()), await pestana());

// El que se pone la sesión (tecla «n» del `claude` de mentira) sale solo; con uno de la persona, no se ve hasta que lo quita.
await c.tamano(1500, 950);
const alTerminal = async (tecla, dicho) => {
  await c.evaluar(`[...document.querySelectorAll('.xterm textarea')].find((t) => t.offsetParent).focus()`);
  await c.teclear(tecla);
  await c.dormir(dicho);
};
await alTerminal('n', 1500);
mira('el que se pone la sesión', await pestana() === 'Nombre del agente 1', await pestana());
await c.captura(`${P}/nombre-propuesto.png`);
await c.evaluar(`${lapiz}.click()`);
await c.teclear('El mío');
await intro();
await cerrada();
await alTerminal('n', 1500);
mira('el de la persona manda', await pestana() === 'El mío', await pestana());
await c.evaluar(`${lapiz}.click()`);
await c.tecla('Backspace', 'Backspace', 8);
await intro();
await cerrada();
await hastaPestana(`!== 'El mío'`);
mira('al quitarlo, el último de la sesión', await pestana() === 'Nombre del agente 2', await pestana());
await alTerminal('c', 2500);
mira('tras /clear no se hereda', /^ManAgents · \d{4}-\d\d-\d\d$/.test(await pestana()), await pestana());
if (c.consola.length) console.log(c.consola.join('\n'));
c.cerrar();
process.exit(mal ? 1 : 0);
