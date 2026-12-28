"""El gancho que le recuerda a una sesión de Claude Code que se ponga nombre: `recordar.py <fichero> <texto>`.

Con cada mensaje, si aún no existe el fichero donde deja su nombre (nombrar.py), añade el texto junto al mensaje. Dicho solo al
principio, en las instrucciones, casi nunca lo hacía (medido el 2026-12-28 con Haiku y Opus). Con `/clear` la conversación es
otra y vuelve a hacer falta. Se ejecuta suelto y nunca estorba: pase lo que pase, sale con 0.
"""

import json
import os
import sys


def main(argumentos, entrada=None):
    try:
        fichero, texto = argumentos
        aviso = json.load(entrada or sys.stdin)
        suceso = aviso.get("hook_event_name")
        if suceso == "SessionStart" and aviso.get("source") == "clear":
            os.unlink(fichero)
        elif suceso == "UserPromptSubmit" and not os.path.exists(fichero):
            # Sin caracteres de fuera de ASCII: la codificación de la salida depende del entorno de la sesión.
            print(json.dumps({"hookSpecificOutput": {"hookEventName": suceso, "additionalContext": texto}}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
