"""La orden con la que un agente le pone nombre a su sesión: `python -I -S nombrar.py "<nombre>"`.

Lo deja en el fichero de `MANAGENTS_NOMBRE`, que es solo de esa sesión; ManAgents lo lee, lo limpia y decide si sale (el de
la persona manda). Se ejecuta suelto, sin el paquete, y nunca estorba: pase lo que pase, sale con 0 y no escribe nada en su
salida.
"""

import os
import sys

LARGO_MAXIMO = 1000  # caracteres que se guardan: el tope de un nombre lo pone quien lo lee


def main(argumentos):
    try:
        ruta = os.environ["MANAGENTS_NOMBRE"]
        nombre = " ".join(argumentos)[:LARGO_MAXIMO]
        if nombre.strip():
            # Entero o nada: quien lo lee puede mirar mientras se escribe. Y el mismo nombre otra vez también es un cambio.
            provisional = f"{ruta}.{os.getpid()}.tmp"
            with open(provisional, "w", encoding="utf-8", errors="replace") as fichero:
                fichero.write(nombre)
            os.replace(provisional, ruta)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
