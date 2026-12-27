// El botón de las notas según la clave `editor`: un enlace, una orden, una orden que no existe, Obsidian si el sistema
// lo tiene y nada si no. Código 1 si algo va mal.
//
// Uso: node editor.mjs <carpeta>   (solo hace falta Chrome: arranca y para él sus ManAgents, ver LEEME.md)
import { spawn } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { conectar } from './cdp.mjs';

if (!process.argv[2]) throw new Error('Falta la carpeta de trabajo (ver LEEME.md)');
const P = mkdtempSync(join(process.argv[2], 'editor-'));
const AQUI = dirname(fileURLToPath(import.meta.url));
const paso = (texto) => console.log(`· ${texto}`);
const exigir = (bien, texto) => { if (bien) paso(texto); else { console.log(`✗ ${texto}`); process.exitCode = 1; } };
const BOTON = '[data-foco="abrir-notas"]';

// Un `xdg-mime` de mentira: que haya o no Obsidian no depende de este equipo.
function conXdgMime(nombre, respuesta) {
  const carpeta = join(P, nombre);
  mkdirSync(carpeta);
  writeFileSync(join(carpeta, 'xdg-mime'), `#!/bin/sh\n${respuesta}\n`);
  chmodSync(join(carpeta, 'xdg-mime'), 0o755);
  return `${carpeta}:${process.env.PATH}`;
}
const CON_OBSIDIAN = conXdgMime('con', '[ "$*" = "query default x-scheme-handler/obsidian" ] && echo obsidian.desktop');
const SIN_OBSIDIAN = conXdgMime('sin', 'exit 0');

const abierta = join(P, 'abierta');
const CASOS = {
  enlace: { editor: 'https://notas.example{ruta}', PATH: CON_OBSIDIAN },
  orden: { editor: ['sh', '-c', 'printf %s "$1" > "$2"', 'x', '{ruta}', abierta], PATH: CON_OBSIDIAN },
  rota: { editor: ['no-existe-este-editor', '{ruta}'], PATH: CON_OBSIDIAN },
  obsidian: { PATH: CON_OBSIDIAN },
  nada: { PATH: SIN_OBSIDIAN },
};

const procesos = [];
process.on('exit', () => procesos.forEach((proceso) => proceso.kill()));
const direcciones = Object.fromEntries(await Promise.all(Object.entries(CASOS).map(async ([nombre, { editor, PATH }], i) => {
  const entorno = { ...process.env, PATH };
  delete entorno.EDITOR_DE_NOTAS;
  if (editor) entorno.EDITOR_DE_NOTAS = JSON.stringify(editor);
  const proceso = spawn('python3', [join(AQUI, 'lanzar.py'), 'falso', String(8795 + i), join(P, `datos-${nombre}`)], { env: entorno });
  procesos.push(proceso);
  const direccion = await new Promise((resolver, rechazar) => {
    let dicho = '';
    const leer = (trozo) => { dicho += trozo; const hay = dicho.match(/http:\/\/\S+#t=[\w-]+/); if (hay) resolver(hay[0]); };
    proceso.stdout.on('data', leer);
    proceso.stderr.on('data', leer);
    proceso.on('exit', () => rechazar(new Error(`ManAgents (${nombre}) no arrancó: ${dicho}`)));
  });
  return [nombre, direccion.replace('#', '?escena=no#')];
})));

const c = await conectar(Number(process.env.PUERTO_CHROME || 9333));
await c.tamano(1500, 950);
const ver = async (nombre) => {
  await c.ir(direcciones[nombre]);
  await c.hasta(`document.querySelector('[data-foco="reglas"]')`, 20000, 'la cabina');
  const visto = await c.evaluar(`(() => { const b = document.querySelector('${BOTON}'); b?.scrollIntoView({ block: 'center' });
    return b && { es: b.tagName, texto: b.textContent, href: b.getAttribute('href'), target: b.getAttribute('target'), rel: b.getAttribute('rel') }; })()`);
  await c.captura(join(P, `${nombre}.png`));
  return visto;
};
const ficha = (nombre) => join(P, `datos-${nombre}`, 'Boveda/Proyectos/ManAgents/Ficha.md');
const igual = (a, b) => JSON.stringify(a) === JSON.stringify(b);

let visto = await ver('enlace');
exigir(igual(visto, { es: 'A', texto: 'Abrir las notas', href: `https://notas.example${ficha('enlace')}`, target: '_blank', rel: 'noopener' }), `enlace https: en otra pestaña — ${JSON.stringify(visto)}`);
visto = await ver('obsidian');
exigir(igual(visto, { es: 'A', texto: 'Abrir en Obsidian', href: `obsidian://open?path=${ficha('obsidian')}`, target: null, rel: null }), `sin la clave y con Obsidian — ${JSON.stringify(visto)}`);
visto = await ver('nada');
exigir(visto === null, `sin la clave ni Obsidian, no hay botón — ${JSON.stringify(visto)}`);

visto = await ver('orden');
exigir(visto?.es === 'BUTTON' && visto.texto === 'Abrir las notas', `orden: un botón — ${JSON.stringify(visto)}`);
if (visto) {
  await c.clic(BOTON);
  exigir(await c.evaluar(`document.querySelector('${BOTON}').disabled`), 'apagado mientras contesta');
  await c.hasta(`!document.querySelector('${BOTON}').disabled`, 5000, 'que vuelva a encenderse');
  exigir(existsSync(abierta) && readFileSync(abierta, 'utf8') === ficha('orden'), 'la orden recibió la ruta de la ficha');
}
visto = await ver('rota');
if (visto) {
  await c.clic(BOTON);
  const aviso = await c.hasta(`(() => { const a = document.getElementById('aviso'); return a && !a.hidden && a.textContent; })()`, 5000, 'el aviso');
  exigir(aviso.includes('no-existe-este-editor'), `si no arranca, se dice: «${aviso}»`);
  await c.captura(join(P, 'rota-aviso.png'));
} else exigir(false, 'con una orden que no existe, el botón sale igual');
exigir(!c.consola.some((linea) => linea.startsWith('[excepción]')), 'sin excepciones en la página');
paso(`capturas en ${P}`);
c.cerrar();
process.exit();
