// El bloque «Servicios» cuando la consulta no contesta, contesta con error o dice que docker no responde: que se diga, que
// se siga preguntando, que vuelva solo a su estado, que un tropiezo suelto no lo haga parpadear y que lo de un proyecto no
// se pinte en otro. Las respuestas son de mentira y las esperas duran la décima parte. Acaba con código 1 si algo va mal.
// node servicios-sin-respuesta.mjs <carpeta de trabajo>   (con la demostración, en cualquiera de los dos idiomas; ver LEEME.md)
import { readFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const [, base, token] = readFileSync(`${P}/demo.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.tamano(1500, 950);
await c.ir('about:blank');
await c.dormir(300);
// Lo que contesta cada proyecto por sus servicios: «bien», «nunca», «a medias» (llegan las cabeceras y no el resto), «error»
// o «docker» (contesta que docker no responde). `tarda`: ms antes de contestar. `retiene`: el proyecto que tarda en cargar.
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  const [pedir, esperar, tope] = [window.fetch, window.setTimeout, AbortSignal.timeout.bind(AbortSignal)];
  window.montaje = { Faro: 'nunca', Marea: 'nunca', tarda: 0, retiene: null, agentes: 'bien', consultas: 0 };
  const contesta = (datos, status = 200) => new Response(JSON.stringify(datos), { status });
  const nunca = (signal) => new Promise((_, rechazar) => signal?.addEventListener('abort', () => rechazar(signal.reason)));
  const web = (nombre, mas) => contesta({ servicios: [{ id: 'web', nombre: 'Web de ' + nombre, tipo: 'compose', puerto: null, contenedores: [], detalle: '', estado: 'en_marcha', ...mas }] });
  window.fetch = async (ruta, mas) => {
    const [, que, nombre] = String(ruta).match(/^\\/api\\/(\\w+)\\?nombre=(\\w+)$/) || [];
    if (que === 'proyecto') {
      const datos = await (await pedir(ruta, mas)).json();
      if (montaje.retiene === nombre) await new Promise((seguir) => esperar(seguir, 1500));
      return contesta({ ...datos, servicios: 1 });
    }
    if (que === 'agentes' && montaje.agentes === 'nunca') return nunca(mas?.signal);
    if (que !== 'servicios') return pedir(ruta, mas);
    montaje.consultas += 1;
    const [como, tarda] = [montaje[nombre], montaje.tarda];
    if (tarda) await Promise.race([new Promise((seguir) => esperar(seguir, tarda)), nunca(mas?.signal)]);
    if (como === 'nunca') return nunca(mas?.signal);
    if (como === 'a medias') return new Response(new ReadableStream({ start: (flujo) => mas?.signal?.addEventListener('abort', () => flujo.error(mas.signal.reason)) }));
    if (como === 'error') return contesta({ error: 'se ha roto (de mentira)' }, 500);
    if (como === 'docker') return web(nombre, { estado: 'desconocido', detalle: 'docker no contesta (de mentira)', sin_contestar: true });
    return web(nombre);
  };
  window.setTimeout = (hacer, ms, ...mas) => esperar(hacer, ms === 2500 || ms === 6000 ? ms / 10 : ms, ...mas);
  AbortSignal.timeout = (ms) => tope(ms / 10);
})()` });

let mal = 0;
const mira = (que, bien, dato = '') => { if (!bien) mal += 1; console.log(`${bien ? '✓' : '✗'} ${que}${bien || dato === '' ? '' : ` · ${dato}`}`); };
const BLOQUE = `document.querySelector('section[aria-label="Servicios"], section[aria-label="Services"]')`;
const bloque = () => c.evaluar(`(${BLOQUE}?.innerText || '').replace(/\\s+/g, ' ')`);
const montar = (cambios) => c.evaluar(`(() => { Object.assign(montaje, { consultas: 0 }, ${JSON.stringify(cambios)}); return true; })()`);
const pulsar = (nombre) => c.evaluar(`[...document.querySelectorAll('#proyectos button')].find((b) => b.textContent.trim().startsWith('${nombre}')).click()`);
const consultas = (n) => c.hasta(`montaje.consultas >= ${n}`, 15000).catch(() => false);
// Espera a que el bloque diga algo; si no llega, cuenta qué decía.
const dira = async (que, patron) => {
  const bien = await c.hasta(`${patron}.test(${BLOQUE}?.innerText || '')`, 6000).catch(() => false);
  mira(que, Boolean(bien), await bloque());
};
// Lo que va diciendo el bloque desde ahora, sin repetir: si hay más de uno, ha cambiado.
const apuntar = () => c.evaluar(`(() => {
  window.dicho = [];
  window.mirando?.disconnect();
  const apunta = () => { const texto = ${BLOQUE}.innerText.replace(/\\s+/g, ' '); if (texto !== dicho.at(-1)) dicho.push(texto); };
  apunta();
  window.mirando = new MutationObserver(apunta);
  mirando.observe(${BLOQUE}, { childList: true, subtree: true, characterData: true });
  return true;
})()`);
const quieto = async (que) => { const dicho = await c.evaluar('dicho'); mira(que, dicho.length === 1, JSON.stringify(dicho)); };

const PREGUNTANDO = /Preguntando a docker|Asking docker/;
const NO_RESPONDE = /ManAgents no responde|ManAgents is not responding/;
const ULTIMO = /Esto es lo último que se supo|This is the last/;
const EN_MARCHA = /En marcha|Running/;
const ROTO = /se ha roto \(de mentira\)/;
const DOCKER = /docker no contesta \(de mentira\)/;
const abrir = async () => {
  await c.ir(`${base}/?escena=no#t=${token}`);
  await c.hasta(`!!${BLOQUE}`, 20000, 'el bloque');
};

// 1. Nunca contesta.
await abrir();
await dira('al abrir, pregunta', PREGUNTANDO);
await dira('si no contesta, lo dice', NO_RESPONDE);
await c.captura(`${P}/servicios-no-responde.png`);
await montar({});
await apuntar();
mira('y sigue preguntando', await consultas(2));
await quieto('sin parpadear entre intento e intento');
await montar({ Faro: 'bien' });
await dira('en cuanto contesta, pinta su estado', EN_MARCHA);
mira('y ya no dice que no responde', !NO_RESPONDE.test(await bloque()), await bloque());

// 2. Los demás fallos, desde el principio.
for (const [como, patron] of [['error', ROTO], ['a medias', NO_RESPONDE], ['docker', DOCKER]]) {
  await montar({ Marea: como });
  await pulsar('Marea');
  await dira(`«${como}» desde el principio: dice qué pasa`, patron);
  await c.captura(`${P}/servicios-${como.replace(' ', '-')}.png`);
  await montar({ Marea: 'bien' });
  await dira(`de «${como}» se recupera`, EN_MARCHA);
  await pulsar('Faro');
  await dira('y el otro proyecto sigue bien', /Web de Faro/);
}

// 3. Con el estado ya sabido, un tropiezo no se nota; si dura, se dice sin perder lo que se sabía.
for (const como of ['error', 'nunca', 'docker']) {
  await montar({ Faro: como });
  await apuntar();
  await consultas(2);
  await montar({ Faro: 'bien' });
  await consultas(2);
  await quieto(`«${como}» una o dos veces no cambia nada`);
}
await montar({ Faro: 'error' });
await dira('si el error dura, lo dice', ROTO);
mira('con lo último que se supo', ULTIMO.test(await bloque()) && EN_MARCHA.test(await bloque()), await bloque());
await c.captura(`${P}/servicios-lo-ultimo.png`);
await montar({ Faro: 'bien' });
await consultas(2);
mira('y al volver se quita, aunque el estado sea el mismo', !ROTO.test(await bloque()), await bloque());
await montar({ Faro: 'docker' });
await dira('si docker sigue sin contestar, lo dice su servicio', DOCKER);
await montar({ Faro: 'bien' });
await dira('y se recupera', EN_MARCHA);

// 4. Lento pero vivo: 15 s de los de verdad en cada consulta.
await montar({ tarda: 1500 });
await consultas(1);
await apuntar();
await consultas(4);
await quieto('un servidor lento no hace parpadear el bloque');
await montar({ tarda: 0 });

// 5. Lo que contesta tarde es de otro proyecto: llega cuando ya se ha elegido el nuevo, que aún está cargando.
await consultas(2);
await montar({ tarda: 1000, retiene: 'Marea', Marea: 'nunca' });
await consultas(1);
await pulsar('Marea');
await c.hasta(`document.querySelector('h1').textContent === 'Marea'`, 8000, 'Marea');
mira('lo que llega tarde de un proyecto no se pinta en otro', !/Web de Faro/.test(await bloque()), await bloque());
await montar({ Marea: 'bien', tarda: 0, retiene: null });
await dira('y se pinta lo suyo', /Web de Marea/);

// 6. Que no contesten los agentes no deja a los servicios sin pintar.
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `Object.assign(montaje, { Faro: 'bien', Marea: 'bien', agentes: 'nunca' })` });
await abrir();
await dira('sin noticias de los agentes, los servicios se pintan igual', EN_MARCHA);

console.log(mal ? `${mal} mal` : 'todo bien');
process.exit(mal ? 1 : 0);
