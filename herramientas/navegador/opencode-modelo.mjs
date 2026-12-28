// Un modelo de mentira, compatible con OpenAI, para usar el `opencode` de verdad sin cuenta, sin gasto y sin enviar nada fuera.
// Lee y edita ficheros del repo de juguete según lo que se le pide: «turno uno», «turno dos» o «turno tres». En el tres,
// además, se pone nombre con la orden que le den sus instrucciones.
// node opencode-modelo.mjs <puerto> <repo de juguete>   (ver LEEME.md)
import http from 'node:http';

const [, , puerto, repo] = process.argv;
if (!repo) throw new Error('Faltan el puerto y el repo de juguete (ver LEEME.md)');
const de = (nombre) => `${repo}/${nombre}.md`;
const PASOS = {
  uno: [
    ['read', { filePath: de('leida') }],
    ['read', { filePath: de('editada') }],
    ['edit', { filePath: de('editada'), oldString: 'viejo', newString: 'nuevo' }],
    ['write', { filePath: de('creada'), content: 'hola\n' }],
  ],
  dos: [['read', { filePath: de('segunda') }]],
  tres: [['read', { filePath: de('tercera') }]],
};
const CONTEXTO = { uno: 41000, dos: 52000, tres: 9000 };
const textoDe = (mensaje) => (typeof mensaje.content === 'string' ? mensaje.content : (mensaje.content || []).map((parte) => parte.text || '').join(''));

http.createServer((peticion, respuesta) => {
  let cuerpo = '';
  peticion.on('data', (datos) => { cuerpo += datos; });
  peticion.on('end', async () => {
    if (!peticion.url.endsWith('/chat/completions')) { respuesta.writeHead(404).end('{}'); return; }
    const { model, messages, tools } = JSON.parse(cuerpo);
    const conHerramientas = Boolean(tools?.length); // la del título va sin ellas
    const ultimo = messages.findLastIndex((mensaje) => mensaje.role === 'user');
    const turno = textoDe(messages[ultimo] || {}).match(/turno (uno|dos|tres)/)?.[1];
    const hechos = messages.slice(ultimo + 1).filter((mensaje) => mensaje.role === 'tool').length;
    const orden = messages.map(textoDe).join('\n').match(/`([^`]+nombrar\.py) "/)?.[1];
    const pasos = turno === 'tres' && orden ? [['bash', { command: `${orden} "Leer el tercero"`, description: 'Ponerse nombre' }], ...PASOS.tres] : PASOS[turno];
    const paso = conHerramientas && turno ? pasos[hechos] : null;
    if (conHerramientas) await new Promise((seguir) => { setTimeout(seguir, 700); }); // que se vea trabajar
    respuesta.writeHead(200, { 'content-type': 'text/event-stream' });
    const mandar = (delta, finish_reason = null, mas = {}) => respuesta.write(`data: ${JSON.stringify({
      id: 'x', object: 'chat.completion.chunk', created: 1, model, choices: [{ index: 0, delta, finish_reason }], ...mas,
    })}\n\n`);
    if (paso) {
      const [name, argumentos] = paso;
      mandar({ role: 'assistant', tool_calls: [{ index: 0, id: `c${Date.now()}`, type: 'function', function: { name, arguments: JSON.stringify(argumentos) } }] });
    } else mandar({ role: 'assistant', content: conHerramientas ? `Hecho el turno ${turno}.` : 'título del modelo' });
    const prompt_tokens = (CONTEXTO[turno] || 100) + hechos * 100;
    mandar({}, paso ? 'tool_calls' : 'stop', { usage: { prompt_tokens, completion_tokens: 20, total_tokens: prompt_tokens + 20 } });
    respuesta.end('data: [DONE]\n\n');
  });
}).listen(Number(puerto), '127.0.0.1');
