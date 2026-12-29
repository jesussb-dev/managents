import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { conectar } from './cdp.mjs';

// Lanzar un agente una sola vez: «Lanzando…», su estado en la tarea, que repintar la lista no devuelva el botón, el
// segundo lanzamiento rechazado, y el botón otra vez al borrarlo. Y lo mismo cuando falla la consulta de agentes: ni
// desaparecen ni se ofrece otro, y lo que cambie mientras tanto se nota después; también si, de dos herramientas, solo falla
// una (el agente de OpenCode se lo inventa el guion). Con el agente simulado de la demostración:
//   LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_PASO=<carpeta>/paso python3 demo-con-agente.py > <carpeta>/demo.log
// El agente no avanza hasta que este guion se lo dice en `paso`: así da igual lo que tarden las capturas.
// Uso: node lanzar-agente.mjs <carpeta> [puerto de Chrome]
const P = process.argv[2];
if (!P) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const SALIDA = process.env.CAPTURAS || P;
const [, base, token] = readFileSync(`${P}/demo.log`, 'utf8').match(/(http:\/\/127\.0\.0\.1:\d+)\/\S*#t=([\w-]+)/);
if (!existsSync(`${P}/paso`)) throw new Error('La demostración tiene que arrancar con MANAGENTS_DEMO_PASO=<carpeta>/paso');
const paso = (cual) => writeFileSync(`${P}/paso`, cual);
const comprobar = (cierto, que) => {
  if (!cierto) throw new Error(`No se cumple: ${que}`);
  console.log(`✓ ${que}`);
};
const RAMA = 'worktree-auto-anadir-pruebas-del-cambio-de-hora-en-los-1c4466';
const CAJA = `[...document.querySelectorAll('[data-lanzador="${RAMA}"]')].find((caja) => caja.offsetParent)`;
const OTRA = `[...document.querySelectorAll('[data-lanzador]:not([data-lanzador="${RAMA}"])')].find((caja) => caja.offsetParent)`;
const ELIGE_OTRA = `!!${OTRA}?.querySelector('[role="group"]')`;
const dice = `(${CAJA}?.innerText || '').replace(/\\s+/g, ' ').trim()`;
const boton = `${CAJA}?.querySelector('[data-foco^="agente-"]')`;

const BLOQUE = `document.querySelector('section[aria-label="Agentes"]')`;
const bloque = `(${BLOQUE}.hidden ? '' : ${BLOQUE}.innerText)`;
const NO_CONTESTA = 'claude no contesta (de mentira)';

const c = await conectar(Number(process.argv[3] || 9333));
await c.tamano(1500, 950);
await c.ir('about:blank');
await c.dormir(300);
c.consola.length = 0;
// Lo que falla lo dice `__falla`. `__turnos` apunta cada consulta de agentes y cada espera entre turnos, que con `__prisa`
// duran la décima parte.
await c.enviar('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  const [pedir, esperar] = [window.fetch, window.setTimeout];
  Object.assign(window, { __mandado: [], __turnos: [], __falla: { agentes: true, servicios: true }, __prisa: true });
  const contesta = (datos, status = 200) => new Response(JSON.stringify(datos), { status });
  const falla = () => contesta({ error: '${NO_CONTESTA}' }, 500);
  window.fetch = async (ruta, mas) => {
    const es = (cual) => String(ruta).startsWith(cual);
    if (es('/api/agentes?')) {
      __turnos.push('agentes');
      if (__falla.agentes || (__falla.una && !ruta.includes('&parcial=1'))) return falla();
      if (__falla.con_opencode) {
        const datos = await (await pedir(ruta, mas)).json();
        const suyo = { id: '0a1b2c3d', herramienta: 'opencode', tarea: 'Un encargo de OpenCode', nombre: '', auto: true, estado: 'terminado', vivo: false,
          desde: '2026-01-01T00:00:00', rama: null, rama_de_su_tarea: null, sesion: null, adjuntable: false, conservado: false, fusion: null };
        datos.agentes = [...datos.agentes, suyo].filter((agente) => agente.herramienta !== __falla.una);
        datos.fallos = __falla.una ? [{ herramienta: __falla.una, motivo: '${NO_CONTESTA}' }] : [];
        return contesta(datos);
      }
    }
    if (es('/api/servicios?') && __falla.servicios) return falla();
    if (es('/api/agente') && mas?.method === 'POST') {
      __mandado.push([ruta, mas]);
      if (__falla.como_queda) return contesta({ ...await (await pedir(ruta, mas)).json(), agentes: null });
    }
    return pedir(ruta, mas);
  };
  window.setTimeout = (hacer, ms, ...mas) => {
    const turno = ms === 2500 || ms === 6000;
    if (turno) __turnos.push(ms);
    return esperar(hacer, turno && __prisa ? ms / 10 : ms, ...mas);
  };
})()` });
const poner = (falla, prisa) => c.evaluar(`(() => { __falla = ${JSON.stringify(falla)}; __prisa = ${prisa}; __turnos = []; return true; })()`);
const consultas = (n) => c.hasta(`__turnos.filter((uno) => uno === 'agentes').length >= ${n} && [...__turnos]`, 20000, `${n} consultas de agentes`);

// 0. Sin haber contestado nunca
await c.ir(`${base}/?escena=no#t=${token}`);
await c.hasta(`!!${boton} && __turnos.length > 1`, 20000, 'la primera consulta, que falla');
comprobar((await c.evaluar(bloque)).includes(NO_CONTESTA), 'si nunca ha contestado, dice por qué no se sabe qué agentes hay');
comprobar(await c.evaluar(`${boton}.disabled && ${boton}.title.includes('${NO_CONTESTA}')`), 'y el botón, sin poder pulsarse, también');
await c.captura(`${SALIDA}/lanzar-0-no-contesta.png`);
const turnos = (await consultas(5)).join(' ');
comprobar(turnos.startsWith('agentes 6000 agentes 6000 agentes 6000 6000 6000 6000 6000 agentes'), `insiste tres veces y luego pregunta menos: ${turnos}`);
for (const nombre of ['Marea', 'Faro']) {
  await poner({ agentes: true, servicios: true }, true);
  await c.evaluar(`[...document.querySelectorAll('#proyectos button')].find((uno) => uno.textContent.trim().startsWith('${nombre}')).click()`);
  await c.hasta(`document.querySelector('h1').textContent === '${nombre}' && __turnos.includes('agentes')`, 10000, nombre);
}
const otraVez = (await consultas(3)).join(' ');
comprobar(/^(6000 )*agentes 6000 agentes 6000 agentes/.test(otraVez), `al elegir otro proyecto se empieza de nuevo: ${otraVez}`);
await c.evaluar('__falla.agentes = false; true');
await c.hasta(`!${boton}.disabled`, 10000, 'el botón, cuando ya se sabe que no hay agente, aunque los servicios sigan fallando');
comprobar(await c.evaluar(`${bloque} === '' && !${boton}.title.includes('${NO_CONTESTA}')`), 'al contestar, se ofrece lanzar y no queda rastro del fallo');
await poner({}, false);

const lanzar = async () => {
  await c.evaluar(`${boton}.click()`);
  await c.hasta(`${CAJA}.querySelectorAll('[role="group"] button').length > 1`, 5000, 'la elección de modelo');
  // Dos clics seguidos en el mismo modelo: el segundo no manda nada.
  await c.evaluar(`(() => { const uno = ${CAJA}.querySelector('[role="group"] button'); uno.click(); uno.click(); return true; })()`);
};
const repintar = async () => {
  await c.evaluar(`(() => { const [tareas, otra] = document.querySelectorAll('[role="tab"]'); otra.click(); tareas.click(); return true; })()`);
};

// 1. Mientras se lanza
await lanzar();
comprobar(await c.evaluar(`${dice} === 'Lanzando…' && ${boton}.disabled`), 'elegido el modelo, dice «Lanzando…» y no se puede pulsar');
await c.captura(`${SALIDA}/lanzar-1-lanzando.png`);
await repintar();
comprobar(await c.evaluar(`${dice} === 'Lanzando…' && ${boton}.disabled`), 'repintar la lista no devuelve el botón');
comprobar(await c.evaluar('window.__mandado.length') === 1, 'dos clics mandan una sola orden');
const otra = `(async () => { const [ruta, mas] = window.__mandado[0]; const r = await fetch(ruta, mas); return r.status + ' ' + (await r.json()).error; })()`;
comprobar(/^409 .*ya se está lanzando/.test(await c.evaluar(otra)), 'otra ventana que lo pida a la vez recibe un 409');

// 2. En marcha, y sin acabar hasta que se le diga
await c.evaluar(`${OTRA}.querySelector('button').click()`);
paso('trabajar'); // con la otra elección ya abierta
await c.hasta(`${dice} === 'Trabajando…'`, 15000, 'su estado en la tarea');
comprobar(await c.evaluar(ELIGE_OTRA), 'la elección abierta en otra tarea no se cierra');
comprobar(await c.evaluar(`!${boton}`), 'con el agente en marcha no hay botón');
comprobar(/^409 .*ya tiene un agente/.test(await c.evaluar(otra)), 'y pedirlo da un 409');
await repintar();
comprobar(await c.evaluar(`${dice} === 'Trabajando…'`), 'tampoco al repintar');
await c.captura(`${SALIDA}/lanzar-2-trabajando.png`);

// Con la consulta fallando: primero una vez suelta, después seguido
const sigueAhi = `${dice} === 'Trabajando…' && !!${BLOQUE}.querySelector('[data-foco^="parar-"]')`;
await poner({ agentes: true }, false);
await c.hasta(`/agentes 2500/.test(__turnos.join(' '))`, 15000, 'una consulta que falla');
comprobar(await c.evaluar(`${sigueAhi} && !${bloque}.includes('${NO_CONTESTA}')`), 'un fallo suelto deja el agente donde estaba, sin decir nada');
await poner({ agentes: true }, true);
const seguidos = await consultas(4);
comprobar(await c.evaluar(sigueAhi), 'tampoco desaparece si sigue fallando');
comprobar(!seguidos.includes(6000) && /^(agentes 2500 ?)+(agentes)?$/.test(seguidos.join(' ').replace(/^2500 /, '')), `y se pregunta al mismo ritmo: ${seguidos.join(' ')}`);
comprobar(await c.evaluar(`${bloque}.includes('Esto es lo último que se supo') && ${bloque}.includes('${NO_CONTESTA}')`), 'si el fallo dura, dice que es lo último que se supo y por qué');
await c.captura(`${SALIDA}/lanzar-2-sin-noticias.png`);
await poner({}, false);
await c.hasta(`!${bloque}.includes('${NO_CONTESTA}')`, 10000, 'el aviso se va al contestar');
comprobar(await c.evaluar(sigueAhi), 'y al contestar otra vez, solo se va el aviso');

// Con dos herramientas, falla una: se ven los de la otra, y de la que falla lo que se sabía, si se sabía
const NOMBRES = { 'claude-code': 'Claude Code', opencode: 'OpenCode' };
const otroBoton = `${OTRA}.querySelector('[data-foco^="agente-"]')`;
const DE_OPENCODE = 'Un encargo de OpenCode';
await poner({ con_opencode: true }, true);
await c.hasta(`${bloque}.includes('${DE_OPENCODE}')`, 10000, 'el agente de OpenCode');
for (const una of Object.keys(NOMBRES)) {
  const porQue = `No se pudo preguntar a ${NOMBRES[una]} por sus agentes: ${NO_CONTESTA}`;
  await poner({ con_opencode: true, una }, false);
  await c.hasta(`/agentes 2500/.test(__turnos.join(' '))`, 15000, 'una consulta a medias');
  comprobar(await c.evaluar(`${sigueAhi} && ${bloque}.includes('${DE_OPENCODE}') && !${bloque}.includes('${NO_CONTESTA}')`), `${una} falla una vez: siguen los dos agentes, sin decir nada`);
  await poner({ con_opencode: true, una }, true);
  await consultas(4);
  comprobar(await c.evaluar(`${sigueAhi} && ${bloque}.includes('${DE_OPENCODE}') && ${bloque}.includes('De ${NOMBRES[una]} se ve lo último que se supo. ${porQue}')`), 'si dura, siguen y dice de cuál es lo último que se supo y por qué');
  await poner({ con_opencode: true }, true);
  await c.hasta(`!${bloque}.includes('${NO_CONTESTA}')`, 10000, 'el aviso se va al contestar');
  // Al volver a entrar en el proyecto no se sabe nada de antes.
  await poner({ con_opencode: true, una }, true);
  for (const nombre of ['Marea', 'Faro']) {
    await c.evaluar(`[...document.querySelectorAll('#proyectos button')].find((uno) => uno.textContent.trim().startsWith('${nombre}')).click()`);
    await c.hasta(`document.querySelector('h1').textContent === '${nombre}'`, 10000, nombre);
  }
  await c.hasta(`${bloque}.includes('${porQue}')`, 10000, 'por qué faltan los de la que no ha contestado nunca');
  const seVen = await c.evaluar(`[!!${BLOQUE}.querySelector('[data-foco^="parar-"]'), ${bloque}.includes('${DE_OPENCODE}'), ${otroBoton}.disabled && ${otroBoton}.title.includes('${porQue}')]`);
  comprobar(String(seVen) === String([una !== 'claude-code', una !== 'opencode', true]), `sin haber contestado nunca ${una}, se ven solo los de la otra, y no se ofrece lanzar: ${seVen}`);
  await c.captura(`${SALIDA}/lanzar-2-sin-${una}.png`);
  await poner({ con_opencode: true }, true);
  await c.hasta(`!${otroBoton}.disabled && ${sigueAhi} && ${bloque}.includes('${DE_OPENCODE}')`, 10000, 'todo, al contestar las dos');
}
await poner({}, false);
await c.hasta(`!${bloque}.includes('${DE_OPENCODE}')`, 10000, 'sin el agente inventado');

// 3. Parado y borrado
await c.clic('[data-foco^="parar-"]');
await c.hasta(`${dice}.startsWith('Parado sin acabar')`, 15000, 'parado');
comprobar(await c.evaluar(`!${boton} && ${dice}.includes('borra antes este agente')`), 'parado, dice qué hacer para lanzar otro');
await c.captura(`${SALIDA}/lanzar-3-parado.png`);
await c.clic('[data-foco^="pedir-borrar-"]');
await c.clic('[data-foco^="borrar-"]');
await c.hasta(`!!${boton} && !${boton}.disabled`, 15000, 'el botón, otra vez');
comprobar(await c.evaluar(dice) === 'Lanzar agente', 'borrado el agente, se puede lanzar otro');

// 4. Hasta el final, lanzado y acabado mientras la consulta falla
await poner({ agentes: true, como_queda: true }, true);
await lanzar();
await c.hasta(`document.getElementById('aviso').textContent.startsWith('Agente lanzado')`, 15000, 'lanzado');
await consultas(4);
comprobar(await c.evaluar(`!!${boton} && ${boton}.disabled`), 'lanzado sin poder leer cómo queda, no se ofrece otro');
await poner({ con_opencode: true, una: 'claude-code' }, true); // la lista contesta, pero sin los de la herramienta que lo ha lanzado
await c.hasta(`${bloque}.includes('${DE_OPENCODE}')`, 10000, 'la lista a medias');
await consultas(2);
comprobar(await c.evaluar(`!!${boton} && ${boton}.disabled`), 'tampoco con la lista a medias: que no salga en ella no es que no esté');
await poner({}, true);
await c.hasta(`${dice} === 'Trabajando…'`, 15000, 'en marcha otra vez');
await poner({ agentes: true }, true);
paso('acabar');
const enElServidor = async () => (await (await fetch(`${base}/api/agentes?nombre=Faro`, { headers: { 'X-ManAgents-Token': token } })).json()).agentes[0].estado;
for (const fin = Date.now() + 30000; await enElServidor() !== 'terminado'; await c.dormir(300)) {
  if (Date.now() > fin) throw new Error('El agente simulado no acaba');
}
comprobar(await c.evaluar(sigueAhi), 'acaba con la consulta fallando: en la página sigue como estaba');
await poner({}, false);
await c.hasta(`!${CAJA} && document.body.innerText.includes('por revisar') && document.body.innerText.includes('Ha terminado')`, 30000, 'acaba');
comprobar(await c.evaluar(`[...document.querySelectorAll('[data-lanzador]')].some((caja) => caja.offsetParent && caja.innerText.includes('Lanzar agente') && !caja.querySelector('button').disabled)`), 'la otra tarea conserva su botón');
comprobar(true, 'al volver a contestar se nota que ha acabado, y la tarea pasa a «por revisar» sin recargar');
await c.captura(`${SALIDA}/lanzar-4-acabado.png`);
const errores = c.consola.filter((linea) => /^\[(error|excepción)/.test(linea) && !linea.includes('409'));
comprobar(!errores.length, `sin errores en la consola ${errores.join(' ¦ ')}`);
process.exit(0);
