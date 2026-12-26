"""Lo que ejecuta cada gancho de Claude Code en una sesión abierta desde el panel.

Recibe el aviso (JSON) por la entrada estándar y apunta una línea corta en el fichero que se le
pasa: suceso, herramienta, ruta o skill, identificador y hora. No copia el contenido de los
ficheros ni lo que escribe la persona: de una orden con «/» solo se queda con el nombre, y de una
de terminal, con las rutas de los ficheros que nombra y que existen.

Se ejecuta suelto (`python -I -S gancho.py <avisos>`), sin el paquete, porque corre una vez por
herramienta y tiene que arrancar deprisa. Nunca estorba a la sesión: pase lo que pase, sale con 0
y no escribe nada en su salida.
"""

import json
import os
import sys
import time

SUCESOS = {
    "SessionStart": "inicio",
    "UserPromptSubmit": "peticion",
    "PreToolUse": "antes",
    "PostToolUse": "despues",
    "PostToolUseFailure": "fallo",
    "Stop": "fin",
    "StopFailure": "cortado",  # en vez de `Stop`, si un error de la API o el límite de uso mata el turno
    "PermissionRequest": "permiso",
    "Notification": "espera",
}
# Los avisos de Claude Code que dicen que espera a la persona. Llegan si no contesta en unos 6 segundos. No dicen
# para qué herramienta: eso lo trae `PermissionRequest`, que salta al instante.
ESPERAS = {"permission_prompt", "elicitation_dialog", "elicitation_url_dialog"}
ORDEN_MAXIMA = 80  # caracteres del nombre de una orden con «/»
RUTAS_MAXIMAS = 40  # ficheros que se apuntan de una orden de terminal
CARPETAS_MAXIMAS = 4
LARGO_MAXIMO = 50_000  # caracteres de una orden de terminal que se miran
# Tras estas palabras viene otro programa, no un fichero.
ANTES_DE_UN_PROGRAMA = {
    "!", "{", "command", "do", "elif", "else", "env", "exec", "if", "nohup", "sudo", "then", "time", "until", "while",
}  # fmt: skip


def _palabras(orden):
    """Las palabras de una orden y, aparte, sus signos (`&&`, `|`, `>`, el salto de línea…). Si no se entiende, hasta donde se pueda."""
    import re
    import shlex

    # Lo que va dentro de un «<<FIN … FIN» es texto: puede nombrar ficheros que la orden no toca.
    orden = re.sub(
        r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", r"\3", orden, flags=re.DOTALL | re.MULTILINE
    )
    partes = shlex.shlex(orden, posix=True, punctuation_chars="();<>|&\n")
    partes.whitespace, partes.whitespace_split, partes.commenters = " \t\r", True, ""
    try:
        for palabra in partes:
            yield palabra, not palabra.strip("();<>|&\n") and palabra != ""
    except ValueError:  # unas comillas sin cerrar
        return


def de_la_orden(orden, carpeta):
    """(carpetas, rutas) de una orden de terminal: por dónde pasa y qué ficheros nombra, de los que existen.

    Es aproximado: no ve los que salen de una variable, de un `*` o de recorrer una carpeta."""
    if not isinstance(carpeta, str) or not os.path.isabs(carpeta):
        return [], []
    carpetas, rutas, aqui = [carpeta], [], carpeta
    programa, a_otra = True, False  # la palabra que viene es un programa; es a dónde va un `cd`
    for palabra, es_signo in _palabras(orden[:LARGO_MAXIMO] if isinstance(orden, str) else ""):
        if es_signo:
            if "<" not in palabra and ">" not in palabra:
                programa, a_otra = True, False
            continue
        if programa:
            nombre, igual, _ = palabra.partition("=")
            if palabra not in ANTES_DE_UN_PROGRAMA and not (igual and nombre.isidentifier()):
                programa, a_otra = False, palabra == "cd"
            continue
        palabra = os.path.expanduser(palabra)
        if a_otra:
            a_otra = False
            otra = os.path.normpath(os.path.join(aqui, palabra))
            if os.path.isdir(otra):
                aqui = otra
                if otra not in carpetas and len(carpetas) < CARPETAS_MAXIMAS:
                    carpetas.append(otra)
            continue
        for base in (aqui, carpeta):  # un `cd` entre paréntesis no vale para lo que sigue
            ruta = os.path.normpath(os.path.join(base, palabra))
            if os.path.isfile(ruta):
                if ruta not in rutas and len(rutas) < RUTAS_MAXIMAS:
                    rutas.append(ruta)
                break
    return carpetas, rutas


def apunte(aviso, ahora, existe=os.path.exists):
    """La línea que se guarda de un aviso, o None si ese aviso no interesa."""
    suceso = SUCESOS.get(aviso.get("hook_event_name"))
    if suceso is None or (suceso == "espera" and aviso.get("notification_type") not in ESPERAS):
        return None
    if suceso == "cortado" and aviso.get("agent_id"):
        return None  # el de un subagente: la conversación sigue
    linea = {"s": suceso, "t": round(ahora, 3), "sesion": aviso.get("session_id")}
    if suceso == "inicio":
        linea["origen"] = aviso.get("source")
    elif suceso == "peticion":
        texto = aviso.get("prompt")
        palabras = texto[1:].split() if isinstance(texto, str) and texto.startswith("/") else []
        if palabras and not texto[1:2].isspace():
            linea["orden"] = palabras[0][:ORDEN_MAXIMA]
    elif suceso == "cortado":
        linea["error"] = aviso.get("error")  # la clase; el mensaje no, que puede traer datos de la cuenta
    elif suceso == "permiso":
        linea["h"] = aviso.get("tool_name")  # solo cuál es: ni la orden ni la pregunta
    elif suceso == "espera" and aviso["notification_type"] != "permission_prompt":
        linea["h"] = "Elicitation"  # un servidor MCP que pide un dato
    elif suceso in ("antes", "despues", "fallo"):
        entrada = aviso.get("tool_input")
        entrada = entrada if isinstance(entrada, dict) else {}
        linea["h"] = aviso.get("tool_name")
        linea["id"] = aviso.get("tool_use_id")
        if linea["h"] == "Skill":
            linea["skill"] = entrada.get("skill")
        elif linea["h"] == "Bash":
            linea["carpetas"], linea["rutas"] = de_la_orden(entrada.get("command"), aviso.get("cwd"))
        else:
            ruta = entrada.get("file_path") or entrada.get("notebook_path")
            linea["ruta"] = ruta
            # Solo antes de escribir se puede saber si el fichero era nuevo.
            if suceso == "antes" and linea["h"] == "Write" and isinstance(ruta, str) and not existe(ruta):
                linea["nuevo"] = True
    return linea


def main(argumentos, entrada=None):
    try:
        linea = apunte(json.load(entrada or sys.stdin), time.time())
        if linea is not None:
            # Una sola escritura corta al final del fichero: dos ganchos a la vez no se mezclan.
            with open(argumentos[0], "a", encoding="utf-8") as avisos:
                avisos.write(json.dumps(linea, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
