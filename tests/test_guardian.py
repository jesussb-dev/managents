"""El guardián: qué rechaza, qué deja pasar y que, si se rompe, rechaza."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from managents import guardian

SESION = "11111111-1111-4111-8111-111111111111"
FUSION = {
    "id": "fusion", "tipo": "orden", "patron": "^gh pr merge(?!.*--match-head-commit)", "motivo": "Pasa el commit.",
    "salta": ["gh pr merge 31 --squash"], "no_salta": ["gh pr merge 31 --match-head-commit c3f41cd"],
}
VETADO = {
    "id": "vetado", "tipo": "contenido", "patron": r"has_table_privilege\(", "ficheros": ["*.sql"], "motivo": "Usa la otra.",
    "salta": ["select has_table_privilege('t')"], "no_salta": ["select has_any_column_privilege('t')"],
}


def textos(linea):
    return [orden.texto for orden in guardian.ordenes(linea)]


class LasOrdenes(unittest.TestCase):
    def test_encuentra_la_orden_se_escriba_como_se_escriba(self):
        for linea in (
            "gh pr merge 3",
            "cd /x && gh pr merge 3",
            "true; gh pr merge 3 | cat",
            "echo a\ngh pr merge 3",
            "GH_TOKEN=x gh pr merge 3",
            "/usr/bin/gh pr merge 3",
            "gh -R yo/repo pr merge 3",
            "sudo -u otro env -u X A=1 timeout 5 gh pr merge 3",
            "if true; then gh pr merge 3; fi",
            "bash -lc 'cd /x && gh pr merge 3'",
            'echo "$(gh pr merge 3)"',
            "x=`gh pr merge 3`",
            "(gh pr merge 3)",
            "gh pr \\\n merge 3",
            "bash <<'FIN'\ngh pr merge 3\nFIN",
            "echo 3 | xargs -n 1 gh pr merge 3",
            "cat <<< hola\ngh pr merge 3",
            "echo $((1<<2))\ngh pr merge 3",
            "echo it's; gh pr merge 3",
            "eval 'gh pr merge 3'",
            "gh pr merge 3 2>&1 > salida",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", [t.removesuffix(" 1") for t in textos(linea)])

    def test_no_la_ve_donde_solo_se_nombra(self):
        for linea in (
            "git commit -m 'explica gh pr merge 3'",
            "git commit -F - <<'FIN'\ngh pr merge 3\nno es' una orden\nFIN",
            'git commit -m "$(cat <<\'FIN\'\ngh pr merge 3\nFIN\n)"',
            "grep -r 'gh pr merge 3' docs",
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_una_comilla_invertida_escapada_es_texto(self):
        for linea in (
            r'gh pr create --title "Explica \`gh pr merge 3\` y mas"',
            r'echo "a \\\`gh pr merge 3\\\` b"',
            "bash <<'FIN'\necho \\`gh pr merge 3\\`\nFIN",
            "cat <<FIN\n\\`gh pr merge 3\\`\nFIN",
            "git commit -F - <<'FIN'\nExplica `gh pr merge 3`\nFIN",
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_la_escapada_que_si_se_ejecuta_se_ve(self):
        """Comprobado con bash: en todas estas, lo de dentro llega a ejecutarse."""
        for linea in (
            r'echo "a \\`gh pr merge 3` b"',  # la barra es la escapada, no la comilla
            r'echo "\` `gh pr merge 3` \`"',
            r"echo '\`'`gh pr merge 3`",
            r"echo '\'`gh pr merge 3`",
            r"echo `echo \`gh pr merge 3\``",
            r'bash -c "echo \`gh pr merge 3\`"',
            r'bash -c "bash -c \"echo \\\`gh pr merge 3\\\`\""',
            r'eval "echo \`gh pr merge 3\`"',
            "bash <<FIN\necho \\`gh pr merge 3\\`\nFIN",
            "bash <<FIN\necho \\\\`gh pr merge 3`\nFIN",  # la ejecuta el de fuera, al preparar el documento
            "cat <<FIN\n`gh pr merge 3`\nFIN",
            "git commit -F - <<FIN\n$(gh pr merge 3)\nFIN",
            r'echo "`\gh pr merge 3 \\`"',  # no se puede partir: acaba en una barra suelta
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_entre_comillas_simples_o_con_el_dolar_escapado_es_texto(self):
        """Comprobado con bash: en ninguna de estas se ejecuta."""
        for linea in (
            "echo 'usa `gh pr merge 3` y ya'",
            "echo 'usa $(gh pr merge 3) y ya'",
            r'echo "usa \$(gh pr merge 3) y ya"',
            "cat <<FIN\n\\$(gh pr merge 3)\nFIN",
            r"echo $'it\'s `gh pr merge 3`'",
            "echo hola # it's `gh pr merge 3`",
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_una_comilla_simple_que_no_abre_nada_no_esconde_lo_que_se_ejecuta(self):
        """Comprobado con bash: en todas estas, lo de dentro llega a ejecutarse."""
        for linea in (
            '''echo "it's `gh pr merge 3` it's"''',
            r"echo \'`gh pr merge 3`\'",
            "# it's\necho \"`gh pr merge 3`\" # it's",
            "cat <<FIN\nit's $(gh pr merge 3) it's\nFIN",
            '''echo "${x:-'$(gh pr merge 3)'}"''',
            "f() {\necho ${x:- #} \"`gh pr merge 3`\"\n}; f",
            '''echo "$(case a in a) echo "it's `gh pr merge 3`";; esac)"''',  # no se sabe seguir: se mira todo
            r'''echo "`echo \"'\" \`gh pr merge 3\` \"'\"`"''',
            r'bash -c "echo \$(gh pr merge 3)"',
            "bash -c 'echo \"$(gh pr merge 3)\"'",
            r"bash -c '\``gh pr merge 3`\`'",
            r"eval 'echo \\`gh pr merge 3`'",
            "bash <<FIN\necho \\$(gh pr merge 3)\nFIN",
            "echo $((1+'$(gh pr merge 3)'))",  # en la aritmética, las simples no hacen texto
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_un_comentario_no_esconde_la_orden_de_otra_linea(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        for linea in (
            "# don't wait\ngh pr merge 3\n# can't fail",
            'echo a # di "hola\ngh pr merge 3\n# y "adiós',
            "x=$(echo a # don't\n)\ngh pr merge 3\ny=$(echo b # can't\n)",
            "# una barra al final no lo alarga \\\ngh pr merge 3",
            "# don't\ngh pr merge 3\necho it's",  # bash ejecuta lo anterior antes de quejarse de la comilla
            "echo a # nota\ngh pr merge 3\necho it's",
            "bash -c '# nota \\\ngh pr merge 3'",  # entre comillas simples no se unen las líneas
            "bash <<'FIN'\n# don't\ngh pr merge 3\n# can't\nFIN",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_una_almohadilla_que_no_abre_comentario_no_esconde_nada(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        for linea in (
            r"echo \ #a; gh pr merge 3",
            "echo $(echo x)#a; gh pr merge 3",
            "echo a\\\n#b; gh pr merge 3",
            "echo ${x:- #}; gh pr merge 3",
            "echo 'a # b'; gh pr merge 3",
            'echo "$(echo "a # b")"; gh pr merge 3',
            "echo $#; gh pr merge 3",
            r'echo \ #"`gh pr merge 3`"',
            'echo $(echo x)#"`gh pr merge 3`"',
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_lo_que_hay_en_un_comentario_no_es_una_orden(self):
        self.assertEqual(textos("echo a # b; gh pr merge 3 > x.sql"), ["echo a"])

    def test_lo_que_no_abre_un_documento_no_esconde_las_lineas_de_despues(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        for linea in (
            "# usa cat <<FIN\ngh pr merge 3\nFIN",
            "echo a # usa cat <<FIN\ngh pr merge 3\nFIN",
            "echo $(echo a # <<FIN\n)\ngh pr merge 3\nFIN",
            "echo 'usa <<FIN'\ngh pr merge 3\nFIN",
            'echo "usa <<FIN"\ngh pr merge 3\nFIN',
            "cat \\<<FIN\ngh pr merge 3\nFIN",
            "echo ${x:-<<FIN}\ngh pr merge 3\nFIN",
            "echo $((1<<FIN))\ngh pr merge 3\nFIN",
            "((x=1<<FIN))\ngh pr merge 3\nFIN",
            "cat <<<FIN\ngh pr merge 3\nFIN",
            "cat <<FIN\n<<B\nFIN\ngh pr merge 3\nB",  # nombrado dentro de otro documento
            "# <<FIN\ngh pr merge 3\nFIN\necho it's",  # bash ejecuta lo anterior antes de quejarse de la comilla
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_un_documento_acaba_donde_acaba_para_bash(self):
        """Comprobado con bash: en estas se ejecuta."""
        for linea in (
            "cat <<A <<B\na\nA\nit's\nB\ngh pr merge 3",
            "cat <<-FIN\nit's\n\tFIN\ngh pr merge 3",
            "cat <<'FIN'\nx \\\nFIN\ngh pr merge 3\nFIN",
            "cat <<FIN # don't\nit's\nFIN\ngh pr merge 3",
            "cat <<FIN\n)\"'\nFIN\ngh pr merge 3",
            "x=`cat <<FIN\nit's\nFIN\n`\ngh pr merge 3",
            "x=$(bash <<'FIN'\n# )\ngh pr merge 3\nFIN\n)",
            'echo "$(cat <<FIN\nit\'s\nFIN)"\ngh pr merge 3',
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))
        # Y en estas, no.
        for linea in (
            "cat <<A <<B\na\nA\ngh pr merge 3\nB",
            "cat <<\\FIN\ngh pr merge 3\nFIN",
            "cat <<'F N'\ngh pr merge 3\nF N",
            "cat <<FIN\nx\n  FIN\ngh pr merge 3\nFIN",
            "cat <<FIN\nx \\\nFIN\ngh pr merge 3\nFIN",
            'cat <<FIN "a\nb"\ngh pr merge 3\nFIN',
            "x=`cat <<FIN\ngh pr merge 3\nit's\nFIN\n`",
            "cat <<-FIN\ngh pr merge 3\n\tFIN",
            "x=$(cat <<FIN\ngh pr merge 3\nFIN)",
            "cat <<FIN\nFIN)\ngh pr merge 3\nFIN",  # fuera de `$(…)`, `FIN)` no lo cierra
            "echo it's\ncat <<FIN\ngh pr merge 3\nFIN",  # tampoco tras una comilla sin cerrar
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_un_documento_que_llega_a_un_shell_por_una_tuberia(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        cuerpo = "\ngh pr merge 3\nFIN"
        for linea in (
            "cat <<FIN | bash" + cuerpo,
            "cat <<'FIN' | bash" + cuerpo,
            "cat <<FIN |& bash" + cuerpo,
            "cat <<FIN |" + cuerpo + "\nbash",  # la tubería sigue después del documento
            "cat <<FIN \\\n| bash" + cuerpo,
            "cat <<FIN 2>/dev/null | tee x | env A=1 /bin/bash -s" + cuerpo,
            "cat <<A <<FIN | bash\na\nA" + cuerpo,
            "{ cat <<FIN" + cuerpo + "\n} | bash",
            "(cat <<FIN" + cuerpo + "\necho) | bash",
            "for i in 1; do cat <<FIN" + cuerpo + "\ndone | bash",
            "cat <<FIN | (cd /; bash)" + cuerpo,
            "cat <<FIN | while true; do bash; break; done" + cuerpo,
            "cat <<FIN > >(bash)" + cuerpo,
            "x=$(cat <<FIN | bash" + cuerpo + "\n)",
            "cat <<FIN | bash" + cuerpo + "\necho it's",  # ejecuta lo anterior antes de quejarse de la comilla
            'echo "$(case a in a) echo "it\'s";; esac)"\ncat <<FIN | bash' + cuerpo,  # no se sabe seguir: se mira todo
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_un_shell_que_no_recibe_el_documento_no_lo_hace_orden(self):
        """Comprobado con bash: en ninguna de estas se ejecuta."""
        cuerpo = "\ngh pr merge 3\nFIN"
        for linea in (
            "git commit -F - <<'FIN' && bash pruebas.sh" + cuerpo,
            "git commit -F - <<'FIN' | tail -1" + cuerpo + "\nbash pruebas.sh",
            "cat <<FIN || bash" + cuerpo,
            "cat <<FIN" + cuerpo + "\necho x | bash",
            "{ cat <<FIN" + cuerpo + "\n}; echo x | bash",
            "cat <<FIN | grep 'a | bash'" + cuerpo,
            "cat <<FIN # | bash" + cuerpo,
            "cat <<FIN | (cat); bash pruebas.sh" + cuerpo,
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_un_texto_que_llega_a_un_shell(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        for linea in (
            "echo 'gh pr merge 3' | bash",
            "echo gh pr merge 3 |\nbash",
            "echo -n 'gh pr merge 3' | bash",
            r"echo -e 'true\ngh pr merge 3' | bash",
            r"printf '%s\n' true 'gh pr merge 3' | bash",
            r"printf '%s %s\n' gh 'pr merge 3' | tee x | sh",
            "{ echo true; echo 'gh pr merge 3'; } | bash",
            "echo 'gh pr merge 3' | (cd /; bash)",
            "echo 'gh pr merge 3' > >(bash)",
            "{ echo 'gh pr merge 3'; } > >(bash)",
            "cat <(echo 'gh pr merge 3') > >(bash)",
            "cat > >(bash) <(echo 'gh pr merge 3')",
            "echo 'gh pr merge 3' | source /dev/stdin",
            "echo 'gh pr merge 3' | xargs -I{} bash -c '{}'",
            "bash <<< 'gh pr merge 3'",
            "cat <<< 'gh pr merge 3' | bash",
            "(bash) <<< 'gh pr merge 3'",
            "bash <(echo 'gh pr merge 3')",
            "source <(echo 'gh pr merge 3')",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_lo_que_escribe_una_sustitucion_que_se_da_a_un_shell(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        escribe = "cat <<'FIN'\ngh pr merge 3\nFIN\n"
        for linea in (
            f'bash -c "$({escribe})"',
            f'bash -c "cd /; $({escribe})"',
            f'bash -c "`{escribe}`"',
            f'eval "$({escribe})"',
            f"eval $({escribe})",
            f"eval `{escribe}`",
            f'echo "$({escribe})" | bash',
            f'bash <<< "$({escribe})"',
            f". <({escribe})",
            "bash -c \"$(echo 'gh pr merge 3')\"",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_un_documento_que_lee_un_shell_que_no_esta_en_su_linea(self):
        """Comprobado con bash: en todas estas se ejecuta."""
        for linea in (
            "bash \\\n -s \\\n <<'FIN'\ngh pr merge 3\nFIN",
            "{\nbash\n} <<FIN\ngh pr merge 3\nFIN",
            "(\nbash\n)<<FIN\ngh pr merge 3\nFIN",
            "while true; do\nbash; break\ndone 0<<FIN\ngh pr merge 3\nFIN",
            "source /dev/stdin <<FIN\ngh pr merge 3\nFIN",
            "cat <<FIN | . /dev/fd/0\ngh pr merge 3\nFIN",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_la_marca_de_un_documento_no_es_un_argumento(self):
        self.assertEqual(textos("gh pr merge 3 0<<FIN --admin\nx\nFIN"), ["gh pr merge 3 --admin"])

    def test_un_texto_que_no_llega_a_un_shell_no_es_una_orden(self):
        """Comprobado con bash: en ninguna de estas se ejecuta."""
        escribe = "cat <<'FIN'\ngh pr merge 3\nFIN\n"
        for linea in (
            "echo 'gh pr merge 3' | grep bash",
            "echo 'gh pr merge 3' > x; bash pruebas.sh",
            "echo 'gh pr merge 3' && bash pruebas.sh",
            "echo 'gh pr merge 3'; echo x | bash",
            "echo x | bash; echo 'gh pr merge 3'",
            "echo 'usa gh pr merge 3' | bash",
            "cat <<< 'gh pr merge 3'",
            "cat <(echo 'gh pr merge 3')",
            f'git commit -m "$({escribe})"',
            f'bash pruebas.sh; git commit -m "$({escribe})"',
            f"bash -c true x \"$({escribe})\"",
            ". ./entorno <<FIN\ngh pr merge 3\nFIN",
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh pr merge")])

    def test_ve_las_ordenes_de_una_sustitucion_de_proceso(self):
        for linea in ("cat <(gh pr merge 3)", "true > >(gh pr merge 3)"):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))
        self.assertIn("gh pr merge $ --admin", textos("gh pr merge $(echo 3) --admin"))  # sigue siendo una sola orden

    def test_una_comilla_sin_cerrar_no_esconde_lo_que_hay_antes_entre_comillas(self):
        """Comprobado con bash: ejecuta lo anterior antes de quejarse de la comilla."""
        for linea in (
            "bash -c 'gh pr merge 3'\necho it's",
            "eval \"gh pr merge 3\"\necho \"a",
            "bash -c 'gh pr merge 3'; x=\"$(case a in a) echo \"it's\";; esac)\"",  # se pierde, pero bash no
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_lo_que_no_se_sabe_seguir_no_se_come_la_orden_de_despues(self):
        """Bash rechaza esta línea entera; aquí, ante la duda, se mira."""
        self.assertIn("gh pr merge 3", textos("echo $(echo a # <<B\nB\ngh pr merge 3"))

    def test_ve_la_sustitucion_con_parentesis_dentro(self):
        for linea in (
            'echo "$(gh pr merge 3 $(echo x))"',
            'echo "$(gh pr merge 3 "(a)")"',
            'echo "$(gh pr merge 3 \')\')"',
            'echo "$(echo "$(echo "$(echo "$(echo "$(gh pr merge 3)")")")")"',
        ):
            with self.subTest(linea):
                self.assertTrue([t for t in textos(linea) if t.startswith("gh pr merge 3")])

    def test_lo_que_hay_entre_dolar_y_comilla_se_lee_como_lo_lee_bash(self):
        for linea in (
            r"echo $'it\'s'; gh pr merge 3; echo \'", r"echo $'a\'b\\'; gh pr merge 3; echo 'c'", r"echo $$'a\'; gh pr merge 3; echo 'x'",
            r"bash -c $'gh pr merge 3'", 'bash -c $"gh pr merge 3"', r"bash -c $'echo it\'s\ngh pr merge 3'", r"$'\x67h' pr merge 3", r"""bash -c "cd /"$'\n'"gh pr merge 3" """,
            r"""echo "$(echo $'a\'b')"; gh pr merge 3; echo \'""", r"x=`echo $'a\'b'`; gh pr merge 3; echo \'",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))
        for linea in (
            r"echo $'it\'s; gh pr merge 3'", r"git commit -m $'it\'s: x; gh pr merge 3' && git status", r"echo $';' gh pr merge 3", r"cut -d $'\t' gh pr merge 3", r"""echo "$$(gh pr merge 3)" """,
        ):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh")])
        self.assertEqual(textos(r"git commit -m $'uno\n\ndos' -n"), ["git commit -m uno  dos -n"])

    def test_los_escapes_valen_lo_que_para_bash(self):
        for texto in (
            r"a\'b\"c\\d\?", r"\a\b\e\E\f\n\r\t\v", r"\1\101\1011\777\8", r"\x41\xc3\xa1\x4g\xg\x{41}z", r"\u41\u00e1\U1f600\u", r"\cA\c\\z\c\1", r"a\0b", r"\q\ á",
        ):
            with self.subTest(texto):
                hecho = subprocess.run(["bash", "-c", f"printf %s $'{texto}'"], capture_output=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"})
                self.assertEqual(guardian._de_ansi(texto), hecho.stdout.decode("utf-8", "replace"))

    def test_un_case_dentro_de_una_sustitucion_no_la_cierra(self):
        for linea in (
            'echo "$(case a in a) gh pr merge 3;; esac)"', "x=\"$(case a in (a) echo ')';; b|c) gh pr merge 3 ;; esac)\"", 'x="$(case $1 in\n# nada )\na) ls;;\nb) gh pr merge 3\nesac\n)"',
            'x="$(case in in in) case b in b) ls;; esac;; *) gh pr merge 3; esac)"', 'x="$(if true; then case a in a) ls;; esac; fi; gh pr merge 3)"', 'x="$(case a in @(a|b)) gh pr merge 3;; esac)"',
            'x="$(case a in a) ls ;& b) ls ;;& c) gh pr merge 3;; esac)"',
            # Ninguno de estos es un `case`: el primer paréntesis cierra.
            'x="$(echo case a in)"; gh pr merge 3', 'x="$(for case in a; do ls; done)"; gh pr merge 3', 'x="$(a=(case b in); ls)"; gh pr merge 3', 'x="$(ls >case a in)"; gh pr merge 3',
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))
        for linea in ('x="$(case a in a) echo \'; gh pr merge 3 ;\';; esac)"; ls', 'x="$(case a in a) echo "it\'s; gh pr merge 3";; esac)"'):
            with self.subTest(linea):
                self.assertFalse([t for t in textos(linea) if t.startswith("gh")])

    def test_unas_comillas_dentro_de_otras_no_esconden_lo_que_sigue(self):
        for linea in ("""x="$(echo 'a"b')"; gh pr merge 3; x="$(echo 'a"b')" """, """bash -c 'gh pr merge 3'; x="$(echo "it's")" """):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_las_opciones_de_env_y_de_sudo_no_se_toman_por_la_orden(self):
        for linea in (
            "env --chdir /x gh pr merge 3", "env --chdir=/x gh pr merge 3", "env --ch /x gh pr merge 3", "env -C /x gh pr merge 3", "env -C/x gh pr merge 3", "env -iC /x A=1 gh pr merge 3",
            "env --unset X -u Y gh pr merge 3", "env -S 'gh pr merge 3'", "env -vS'-C /x gh pr' merge 3", "env --split-string='gh pr merge 3'", "env - gh pr merge 3", "env -- gh pr merge 3",
            "sudo --chdir /x gh pr merge 3", "sudo -nD /x gh pr merge 3", "sudo --user=yo -E gh pr merge 3", "sudo --user yo -p x gh pr merge 3", "env -C /x bash -c 'gh pr merge 3'",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_las_de_los_demas_que_ejecutan_otra_orden_tampoco(self):
        """La orden es la que dice la ayuda de cada programa. Aquí no se ejecutan: no hace falta tenerlos."""
        for linea in (
            "timeout -s KILL 5 gh pr merge 3", "timeout -k 5 10 gh pr merge 3", "timeout --signal KILL --kill-after=5 10m gh pr merge 3", "timeout --sig KILL 5 gh pr merge 3", "timeout -vs KILL 5 gh pr merge 3",
            "timeout -sKILL 5 gh pr merge 3", "timeout $T gh pr merge 3", 'timeout "$(cat t)" gh pr merge 3', "timeout -- 5 gh pr merge 3",
            "xargs -I % gh pr merge 3", "xargs -I {} gh pr merge 3", "xargs -n 1 -P 4 -d '\\n' gh pr merge 3", "xargs -rn1 gh pr merge 3", "xargs -0L 1 gh pr merge 3", "xargs -a lista -E fin gh pr merge 3",
            "xargs --max-args 1 --delimiter , gh pr merge 3", "xargs --arg-file=lista --max-procs 4 gh pr merge 3", "xargs --process-slot-var V gh pr merge 3", "xargs -s 1000 gh pr merge 3",
            "nice -n 5 gh pr merge 3", "nice -5 gh pr merge 3", "nice -n -5 gh pr merge 3", "nice --adjustment 5 gh pr merge 3", "ionice -c 3 gh pr merge 3", "ionice -c2 -n 0 -t gh pr merge 3", "ionice --class idle gh pr merge 3",
            "chrt -b 0 gh pr merge 3", "chrt -b gh pr merge 3", "chrt -f $P gh pr merge 3", "chrt -d --sched-runtime 9 -P 9 0 gh pr merge 3", "taskset 0x3 gh pr merge 3", "taskset -c 0,1 gh pr merge 3",
            "exec -a nombre gh pr merge 3", "exec -cla nombre gh pr merge 3", "exec gh pr merge 3", "nohup gh pr merge 3", "time -p gh pr merge 3", "/usr/bin/time -f %e -o f gh pr merge 3", "command time --format %e gh pr merge 3",
            "stdbuf -oL gh pr merge 3", "stdbuf -o L -e 0 gh pr merge 3", "stdbuf --output L gh pr merge 3", "setsid gh pr merge 3", "setsid -fw gh pr merge 3",
            "flock f gh pr merge 3", "flock -n f gh pr merge 3", "flock -w 5 -E 3 f gh pr merge 3", "flock --timeout 5 f gh pr merge 3", "flock --fcntl --start 0 --length 1 f gh pr merge 3", "flock $F gh pr merge 3",
            "flock f -c 'gh pr merge 3'", "flock -x f --command 'cd /x && gh pr merge 3'", "exec 9>f; flock -n 9; gh pr merge 3", "echo 'gh pr merge 3' | flock f bash",
            "sudo flock f timeout -s KILL 5 xargs -I % nice -n 5 gh pr merge 3",
            # Con lo que pone `xargs` delante de la orden, o con un hueco que se llama como algo que apunta el guardián.
            "xargs -I % chrt -f % gh pr merge 3", "xargs -I % timeout % gh pr merge 3", "xargs -I 0 bash -c \"$(echo 'gh pr merge 3') 0\"",
        ):
            with self.subTest(linea):
                self.assertIn("gh pr merge 3", textos(linea))

    def test_un_valor_que_solo_va_pegado_no_se_come_la_orden(self):
        for opcion in ("-i", "-i%", "-0i", "-l", "-l2", "-e", "-efin", "--replace", "--replace=%", "--eof", "--max-lines", "--max-lines=2"):
            with self.subTest(opcion):
                self.assertEqual(textos(f"xargs {opcion} gh pr merge 3"), ["gh pr merge 3"])

    def test_lo_que_no_es_la_orden_que_ejecutan_no_se_toma_por_ella(self):
        for linea, suya in (
            ("timeout 5 echo gh pr merge 3", "echo gh pr merge 3"), ("flock f echo gh pr merge 3", "echo gh pr merge 3"), ("flock -n f grep -c 'gh pr merge 3' notas", "grep -c gh pr merge 3 notas"),
            ("setsid git commit -m 'gh pr merge 3'", "git commit -m gh pr merge 3"), ("flock gh pr merge 3", "pr merge 3"), ("flock -n 9", ""), ("taskset -p 700", ""), ("ionice -c 3 -p 700", ""), ("chrt -m", ""), ("xargs -n 1", ""),
            ("exec -a gh true pr merge 3", "true pr merge 3"), ("timeout -s gh 5 pr merge 3", "pr merge 3"),
        ):
            with self.subTest(linea):
                self.assertEqual(textos(linea), [suya])

    def test_que_pone_xargs_y_donde(self):
        """Contra `xargs`: en cada palabra, si lo que le llega está dentro de ella o suelto detrás."""
        for opciones in (
            "", "-n 1", "-L 1", "-r", "-I %", "-I%", "-i", "-i%", "--replace", "--replace=%", "--repl=%", "-ri%", "-n 1 -I %", "-L 1 -I %", "-I % -n 1", "-I % -n1", "-I % --max-args=1", "-I % -n 2", "-I % -L 1", "-I % -l",
            "-I % --max-lines", "-I % -I {}", "-I a", "-I '%%'",
        ):
            linea = f"xargs {opciones} echo a% '%b' '{{}}' \\{{\\}} %%"
            with self.subTest(linea):
                salida = subprocess.run(["bash", "-c", linea], input="<llega>\n", capture_output=True, text=True, timeout=20).stdout.split()
                orden, = guardian.ordenes(linea)
                self.assertEqual([p is None for p in orden.sabidas()], ["<llega>" in p for p in salida[:5]])
                self.assertEqual((orden.partes[1:], orden.anade), (["a%", "%b", "{}", "{}", "%%"], len(salida) > 5))

    def test_muy_anidada_no_lo_atasca(self):
        orden = "from managents import guardian; guardian.ordenes('echo ' + '$((1+' * 30 + '1' + '))' * 30)"
        subprocess.run([sys.executable, "-c", orden], cwd=Path(__file__).parents[1], timeout=20, check=True)

    def test_en_que_ficheros_escribe(self):
        for linea, ruta in (
            ("cat > A.java <<'FIN'\nclass A {}\nFIN", "A.java"),
            ("echo x >> A.java", "A.java"),
            ("echo x | tee -a A.java", "A.java"),
            ("sed -i s/a/b/ A.java", "A.java"),
            ("cp /tmp/x A.java", "A.java"),
            # Las que ejecutan otra orden y escriben ellas en un fichero.
            ("/usr/bin/time -o A.java ls", "A.java"), ("command time -oA.java ls", "A.java"), ("env time --output=A.java ls", "A.java"), ("\\time --output A.java ls", "A.java"), ("/usr/bin/time --out A.java ls", "A.java"),
            ("/usr/bin/time -a -o A.java ls", "A.java"), ("/usr/bin/time -vao A.java ls", "A.java"), ("/usr/bin/time -f %e -o A.java ls", "A.java"), ("timeout 5 /usr/bin/time -o A.java nice ls > B.java", "A.java"),
            ("/usr/bin/time -o A.java", "A.java"), ("bash -c '/usr/bin/time -o A.java ls'", "A.java"),
        ):
            with self.subTest(linea):
                self.assertIn(ruta, [r for orden in guardian.ordenes(linea) for r in guardian.escritos(orden)])
        for linea in ("cat A.java | sed s/a/b/", "/usr/bin/time -f A.java ls", "/usr/bin/time -p cat A.java", "time ls -o A.java", "stdbuf -o L ls", "flock -o A.java ls", "/usr/bin/time -o"):
            with self.subTest(linea):
                self.assertEqual([r for orden in guardian.ordenes(linea) for r in guardian.escritos(orden)], [])


class ConSkills(unittest.TestCase):
    MODO = "claude"

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name).resolve()
        self.skills, self.propia, self.repo = (self.raiz / n for n in ("Skills", "propia", "repo"))
        for carpeta in (self.skills, self.propia, self.repo):
            carpeta.mkdir()
        self.skill("git-github", reglas=[FUSION])
        self.skill("postgresql", lectura=["*.sql"], reglas=[VETADO])
        (self.propia / "ajustes.json").write_text(json.dumps({"skills": str(self.skills), "idioma": "es"}))
        self.memoria = guardian.Memoria(self.propia)

    def skill(self, nombre, **datos):
        (self.skills / nombre).mkdir(exist_ok=True)
        (self.skills / nombre / "SKILL.md").write_text("x")
        (self.skills / nombre / "reglas.json").write_text(json.dumps(datos))

    def aviso(self, suceso, herramienta=None, modo=None, sesion=SESION, agente=None, **mas):
        entrada = {k: mas.pop(k) for k in ("command", "file_path", "content", "old_string", "new_string", "skill", "offset") if k in mas}
        aviso = {"hook_event_name": suceso, "session_id": sesion, "cwd": str(self.repo), "tool_name": herramienta, "tool_input": entrada, **mas}
        if agente:
            aviso["agent_id"] = agente
        salida = io.StringIO()
        codigo = guardian.main([modo or self.MODO], io.StringIO(json.dumps(aviso)), salida, self.propia)
        self.assertEqual(codigo, 0)
        if not salida.getvalue():
            return None, ""
        dicho = json.loads(salida.getvalue())["hookSpecificOutput"]
        return dicho["permissionDecision"], dicho["permissionDecisionReason"]

    def bash(self, orden, **mas):
        return self.aviso("PreToolUse", "Bash", command=orden, **mas)

    def escribir(self, ruta, contenido="", **mas):
        return self.aviso("PreToolUse", "Write", file_path=str(self.repo / ruta), content=contenido, **mas)


class LaLectura(ConSkills):
    def test_no_deja_tocar_el_fichero_hasta_cargar_su_skill(self):
        decision, motivo = self.escribir("V1.sql")
        self.assertEqual(decision, "deny")
        self.assertIn("«postgresql»", motivo)
        self.aviso("PostToolUse", "Skill", skill="git-github")
        self.assertEqual(self.escribir("V1.sql")[0], "deny")
        self.aviso("PostToolUse", "Skill", skill="postgresql")
        self.assertEqual(self.escribir("V1.sql"), (None, ""))

    def test_tampoco_desde_la_terminal(self):
        self.assertIn("«postgresql»", self.bash("echo 'select 1' > V1.sql")[1])
        self.assertEqual(self.bash("cat V1.sql"), (None, ""))

    def test_los_demas_ficheros_no_la_piden(self):
        self.assertEqual(self.escribir("a.txt"), (None, ""))

    def test_leerlos_no_la_pide(self):
        for herramienta in ("Read", "Grep"):
            self.assertEqual(self.aviso("PreToolUse", herramienta, file_path=str(self.repo / "V1.sql")), (None, ""))

    def test_vale_si_la_escribe_la_persona_o_si_se_lee_entera(self):
        self.aviso("UserPromptExpansion", command_name="postgresql")
        self.assertEqual(self.escribir("V1.sql"), (None, ""))
        fichero = str(self.skills / "postgresql" / "SKILL.md")
        self.aviso("PostToolUse", "Read", sesion="otra", file_path=fichero, offset=3)
        self.assertEqual(self.escribir("V1.sql", sesion="otra")[0], "deny")
        self.aviso("PostToolUse", "Read", sesion="otra", file_path=fichero)
        self.assertEqual(self.escribir("V1.sql", sesion="otra"), (None, ""))

    def test_un_subagente_tiene_que_cargar_la_suya(self):
        self.aviso("PostToolUse", "Skill", skill="postgresql")
        self.assertEqual(self.escribir("V1.sql", agente="a1")[0], "deny")
        self.aviso("PostToolUse", "Skill", skill="postgresql", agente="a1")
        self.assertEqual(self.escribir("V1.sql", agente="a1"), (None, ""))

    def test_se_olvida_al_compactar_y_no_al_reanudar(self):
        self.aviso("PostToolUse", "Skill", skill="postgresql")
        self.aviso("SessionStart", source="resume")
        self.assertEqual(self.escribir("V1.sql"), (None, ""))
        self.aviso("SessionStart", source="compact")
        self.assertEqual(self.escribir("V1.sql")[0], "deny")


class LasReglas(ConSkills):
    def test_rechaza_la_orden_y_dice_por_que(self):
        decision, motivo = self.bash("cd /x && gh pr merge 3 --squash")
        self.assertEqual(decision, "deny")
        self.assertIn("Regla «fusion» (git-github): Pasa el commit.", motivo)
        self.assertEqual(self.bash("gh pr merge 3 --match-head-commit abc"), (None, ""))

    def test_una_excepcion_vale_una_vez(self):
        self.memoria.permitir("fusion")
        self.assertEqual(self.bash("gh pr merge 3"), (None, ""))
        self.assertEqual(self.bash("gh pr merge 3")[0], "deny")

    def test_el_contenido_que_se_anade_salta_y_el_que_ya_estaba_no(self):
        self.aviso("PostToolUse", "Skill", skill="postgresql")
        mala = "select has_table_privilege('t');"
        self.assertIn("«vetado»", self.escribir("V1.sql", f"a\n{mala}\n")[1])
        (self.repo / "V1.sql").write_text(f"a\n{mala}\n")
        self.assertEqual(self.escribir("V1.sql", f"b\n{mala}\n"), (None, ""))
        editar = lambda antes, despues: self.aviso(  # noqa: E731
            "PreToolUse", "Edit", file_path=str(self.repo / "V1.sql"), old_string=antes, new_string=despues
        )
        self.assertIn("«vetado»", editar("a", mala)[1])
        self.assertEqual(editar(mala, f"{mala}\nb"), (None, ""))

    def test_una_regla_rota_lo_para_todo_y_dice_cual(self):
        rotas = {
            "no salta con su caso": {**FUSION, "salta": ["gh pr view"]},
            "salta con el que no debe": {**FUSION, "no_salta": ["gh pr merge 3"]},
            "sin casos": {**FUSION, "no_salta": []},
            "patrón": {**FUSION, "patron": "("},
            "comprobación": {**FUSION, "comprobacion": "nada"},
            "clave": {**FUSION, "patrón": "x"},
            "contenido sin ficheros": {**VETADO, "ficheros": []},
            "repetida": {**FUSION, "id": "vetado"},
        }
        for nombre, regla in rotas.items():
            with self.subTest(nombre):
                self.skill("git-github", reglas=[regla])
                decision, motivo = self.bash("ls")
                self.assertEqual(decision, "deny")
                self.assertIn("reglas.json", motivo)

    def test_sin_ajustes_o_sin_skills_rechaza(self):
        shutil.rmtree(self.skills)
        self.assertEqual(self.bash("ls")[0], "deny")
        (self.propia / "ajustes.json").unlink()
        self.assertEqual(self.bash("ls")[0], "deny")


class LosControles(ConSkills):
    def test_no_se_saltan_los_ganchos_de_git(self):
        for orden in (
            "git commit --no-verify -m x", "git commit -nm x", "git commit -qam x -n", "git push --no-verify", "git -C /x commit --no-veri",
            "git -c hook.managents.enabled=false commit -m x", "git -c core.hooksPath=/dev/null commit", "git config --unset core.hooksPath",
            "git config hook.managents.enabled false", "git config --local --remove-section hook.managents", "git config --edit",
            "GIT_CONFIG_COUNT=1 git commit", "export GIT_CONFIG_GLOBAL=/x",
            "managents reglas permitir fusion", "managents reglas desactivar repo",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden)[0], "deny")

    def test_la_configuracion_de_git_no_se_cambia_con_una_variable(self):
        """De cualquiera de las maneras en que le llega a git: la exporta la orden, o ya lo estaba, o lo hace `set -a`."""
        for orden in (
            "declare -x GIT_CONFIG_COUNT=1", "typeset -x GIT_CONFIG_COUNT=1; git commit", "f() { declare -gx GIT_CONFIG_COUNT=1; }; f; git commit", "f() { local -x GIT_CONFIG_COUNT=1; git commit; }; f",
            "GIT_CONFIG_COUNT=1; declare -rx GIT_CONFIG_COUNT", "declare -r -x GIT_CONFIG_COUNT", "export GIT_CONFIG_COUNT; readonly GIT_CONFIG_COUNT=1", "readonly GIT_CONFIG_COUNT=1; git commit",
            "set -a; GIT_CONFIG_COUNT=1; git commit", "set -a; declare GIT_CONFIG_COUNT=1; git commit", "set -o allexport; typeset -i GIT_CONFIG_COUNT+=1; git commit", "builtin declare -x A=1 GIT_CONFIG_GLOBAL=/x",
            "echo /x | xargs git config core.hooksPath", "echo /x | xargs -I % git config core.hooksPath %",
            "bash -c 'declare -x GIT_CONFIG_COUNT=1; git commit'", "declare -x -- GIT_CONFIG_COUNT",
        ):
            with self.subTest(orden):
                decision, motivo = self.bash(orden)
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith("Los ganchos de git"), motivo)
        for orden in (
            "declare -p GIT_CONFIG_COUNT", "declare -px GIT_CONFIG_COUNT", "declare +x GIT_CONFIG_COUNT", "declare -x OTRA=GIT_CONFIG_COUNT", "declare -x MI_GIT_CONFIG=1", "typeset -x A=1; git commit -m x",
            "echo x | xargs -I % git config core.hooksPath", "echo x | xargs git config --get core.hooksPath", "echo GIT_CONFIG_COUNT=1", "unset GIT_CONFIG_COUNT", "set -a; A=1; git commit -m GIT_CONFIG_COUNT=1",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden), (None, ""))

    def test_lo_normal_pasa(self):
        for orden in (
            "git commit -m 'sin --no-verify'", "git commit -am -n", "git commit -mn", "git push -n", "git config core.hooksPath",
            "git config --local --get hook.managents.command", "git config user.name x", "git hook list pre-commit",
            "managents reglas estado", "managents --demo", "cat .claude/settings.json", "git log --oneline", "npm test",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden), (None, ""))

    def test_cambiar_los_controles_se_pregunta_y_al_agente_autonomo_se_le_rechaza(self):
        rutas = (
            self.repo / ".claude" / "settings.local.json", self.repo / ".git" / "config",
            self.skills / "git-github" / "reglas.json", self.propia / "guardian.py", Path.home() / ".claude" / "settings.json",
        )
        for modo, esperado in (("claude", "ask"), ("agente", "deny")):
            for ruta in rutas:
                with self.subTest(modo, ruta=ruta.name):
                    self.assertEqual(self.aviso("PreToolUse", "Write", modo=modo, file_path=str(ruta), content="")[0], esperado)
                    for orden in (f"echo x > {ruta}", f"rm {ruta}", f"python3 x.py {ruta}"):
                        self.assertEqual(self.bash(orden, modo=modo)[0], esperado, orden)

    def test_por_un_enlace_tambien_es_un_control(self):
        enlace = self.raiz / "enlace"
        enlace.symlink_to(self.skills / "git-github")
        self.assertEqual(self.bash(f"rm {enlace}/reglas.json")[0], "ask")

    def con_controles(self):
        for ruta in (".claude/settings.local.json", ".git/config", "sub/a.txt", ".claude/worktrees/x/a.txt", "otro/.claude/settings.json"):
            (self.repo / ruta).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / ruta).write_text("{}")

    def test_no_se_cambian_desde_otra_carpeta_ni_con_la_carpeta_entera(self):
        self.con_controles()
        for orden in (
            "cd .claude && echo x > settings.local.json", "cd .claude && rm settings.local.json", "cd sub; cd ../.claude; rm settings.local.json",
            "(cd sub && ls) && rm .claude/settings.local.json", "pushd .claude && rm settings.local.json", "bash -c 'cd .claude && rm settings.local.json'",
            "cd sub && rm -rf ../.claude", "rm -rf .claude", "rm -rf .claude/", "rm -rf ./.claude", f"rm -rf {self.repo}", "rm .claude/*", "rm .claude/settings*",
            "mv .claude x", "mv ./.claude ./x", "mv .claude/settings.local.json x", "cp /tmp/settings.local.json .claude/", "cp -t .claude /tmp/settings.local.json",
            "cp --target-directory=.claude /tmp/settings.local.json", "install -m 644 /tmp/config .git", "cp -r otro/.claude .", "cp -r otro/. .", "cp -rT otro/.claude .claude",
            "rsync -a otro/ ./", "rsync -a --delete sub/ .claude/", "ln -sf /tmp/settings.local.json .claude/", "find .claude/settings.local.json -delete",
            "find .claude -type f -delete", "find . -name 'settings*' -exec rm {} +", "find . -name .claude -exec rm -rf {} +", "chmod -R 000 .claude",
            f"rm -rf {self.propia}", f"rm -rf {self.skills}/git-github", f"cd {self.propia} && rm guardian.py", "dd if=/dev/null of=.claude/settings.local.json",
            "/usr/bin/time -o .claude/settings.local.json ls", "/usr/bin/time --output=.claude/settings.local.json ls", "cd .claude && command time -ao settings.local.json ls",
        ):
            for modo, esperado in (("claude", "ask"), ("agente", "deny")):
                with self.subTest(orden, modo=modo):
                    self.assertEqual(self.bash(orden, modo=modo)[0], esperado)

    def test_lo_que_no_los_toca_pasa_tambien_en_el_agente(self):
        self.con_controles()
        (self.raiz / "lejos/.git").mkdir(parents=True)
        for orden in (
            "cd .claude && ls", "cat .claude/settings.local.json", "find . -name '*.pyc' -delete", "find . -name __pycache__ -exec rm -rf {} +",
            "find .claude -name '*.md' -exec cat {} +", "find . -type f -exec grep x {} +", "rm -rf sub", "rm -rf .claude/worktrees/x", "mv sub sub2", "cp -r sub otro",
            "cp a.txt .", "cp -r sub .", "cp notas.md .claude/", "rsync -a sub/ copia/", f"rm -rf {self.raiz}/lejos", f"rm -rf {self.raiz}/lejos/.git", "mkdir -p .claude/worktrees/y",
            "(cd .claude && ls); rm config", 'D=$(mktemp -d); cd "$D" && git init -q .; cd - && rm -rf "$D"', "cd .claude && for d in *; do ls $d; done", "cp -r . /tmp/copia", "git add .", "python3 -m unittest discover -s tests -t .", "/usr/bin/time -o tiempos.txt cat .claude/settings.local.json", "tar czf /tmp/x.tgz .",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, modo="agente"), (None, ""))

    def test_xargs_no_estorba_a_lo_de_siempre(self):
        self.con_controles()
        for orden in (
            "ls tests/test_*.py | xargs -P 4 -I{} python3 -m unittest {}", "git ls-files | xargs grep -n x", "find /tmp/x -name '*.tmp' -print0 | xargs -0 rm -f", "ls | xargs -I % rm -rf /tmp/%", "git ls-files | xargs sed -i s/a/b/",
            "ls | xargs -I % cp % copia/", "ls | xargs -I % sh -c 'echo % > /tmp/%.txt'", "git branch | xargs -n 1 git branch -d", "git ls-files | xargs git add", "ls | xargs -I % git -C % status", "ls | xargs -I % git log -1 %", "echo a | xargs", "ls | xargs -I % sh -c 'cd % && ls'",
            "ls | xargs mv -t copia", "ls | xargs -I % tee %", "ls | xargs -I % /usr/bin/time -o %.txt ls", "xargs -I", "xargs -I %", "ls | xargs -I '' echo", "ls | xargs -I '$(x)' echo '$(x)'", "ls | xargs -I 0 echo $(date)0",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, modo="agente"), (None, ""))
        for orden in ("ls | xargs -I % cp % .claude/settings.local.json", "ls | xargs rm .claude/settings.local.json", "ls | xargs -I % sh -c 'echo % > .claude/settings.local.json'", "ls | xargs -I a rsync -a --delete sub/ .claude/"):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, modo="agente")[0], "deny")

    def test_una_pregunta_no_tapa_un_rechazo_que_viene_despues(self):
        self.assertEqual(self.bash("rm .claude/settings.json; gh pr merge 3")[0], "deny")


class SiCambianLosAjustes(ConSkills):
    """Claude Code relee sus ajustes a media sesión y, si ya no están los ganchos, deja de llamar al guardián. Con su suceso
    `ConfigChange` se le dice que no los aplique. Visto con el real, 2.1.358."""

    def setUp(self):
        super().setUp()
        self.casa = self.raiz / "casa"
        self.local, self.del_repo = (self.repo / ".claude" / n for n in ("settings.local.json", "settings.json"))
        self.guion = self.propia / "guardian.py"
        self.ganchos = {"PreToolUse": [{"hooks": [{"type": "command", "command": f"python3 {self.guion} claude"}]}]}
        ajustes = json.loads((self.propia / "ajustes.json").read_text())
        (self.propia / "ajustes.json").write_text(json.dumps({**ajustes, "ganchos": self.ganchos}))
        limpio = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE"))}
        entorno = mock.patch.dict(os.environ, {**limpio, "HOME": str(self.casa), "CLAUDE_PROJECT_DIR": str(self.repo)}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.git("hook.managents.command", f"python3 {self.guion} git")
        self.suyo = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "mio"}]}]}}
        self.bien = {**self.suyo, "hooks": {"PreToolUse": [*self.suyo["hooks"]["PreToolUse"], *self.ganchos["PreToolUse"]]}}
        self.local.parent.mkdir()
        self.poner(self.bien)

    def git(self, *orden):
        subprocess.run(["git", "config", "--local", *orden], cwd=self.repo, check=True)

    def poner(self, datos, donde=None):
        donde = donde or self.local
        donde.parent.mkdir(parents=True, exist_ok=True)
        donde.write_text(datos if isinstance(datos, str) else json.dumps(datos))

    def cambia(self, origen="local_settings", modo="claude"):
        aviso = {"hook_event_name": "ConfigChange", "session_id": SESION, "cwd": str(self.repo), "source": origen}
        salida = io.StringIO()
        self.assertEqual(guardian.main([modo], io.StringIO(json.dumps(aviso)), salida, self.propia), 0)
        return bool(salida.getvalue()) and json.loads(salida.getvalue())["decision"] == "block"

    def test_un_cambio_que_no_los_quita_se_aplica(self):
        for origen in ("local_settings", "project_settings", "user_settings"):
            self.assertFalse(self.cambia(origen), origen)
        self.assertEqual(json.loads(self.local.read_text()), self.bien)

    def test_quitarlos_no_se_aplica_y_vuelven_con_lo_demas_que_hubiera(self):
        for como, datos, queda in (
            ("sin los suyos", self.suyo, self.bien), ("vacío", {}, {"hooks": self.ganchos}),
            ("apagados", {**self.bien, "disableAllHooks": True}, self.bien),
            ("cambiados", {"hooks": {"PreToolUse": [{"matcher": "Nada", **self.ganchos["PreToolUse"][0]}]}}, {"hooks": self.ganchos}),
        ):
            with self.subTest(como):
                self.poner(datos)
                self.assertTrue(self.cambia())
                self.assertEqual(json.loads(self.local.read_text()), queda)
                self.assertFalse(self.cambia(), "lo que se acaba de reponer sí se aplica")

    def test_tambien_si_desaparece_la_carpeta(self):
        shutil.rmtree(self.local.parent)
        self.assertTrue(self.cambia())
        self.assertEqual(json.loads(self.local.read_text()), {"hooks": self.ganchos})

    def test_unos_que_no_se_entienden_no_se_aplican_ni_se_pisan(self):
        for texto in ("{", "[]", '{"hooks": 3}'):
            with self.subTest(texto):
                self.poner(texto)
                self.assertTrue(self.cambia())
                self.assertEqual(self.local.read_text(), texto)

    def test_apagarlos_desde_otros_ajustes_tampoco(self):
        for origen, donde in (("project_settings", self.del_repo), ("user_settings", self.casa / ".claude" / "settings.json")):
            with self.subTest(origen):
                self.poner({"disableAllHooks": True}, donde)
                self.assertTrue(self.cambia(origen))
                self.poner({**self.bien, "disableAllHooks": False})  # los locales mandan sobre esos
                self.assertFalse(self.cambia(origen))
                self.poner(self.bien)
                donde.unlink()

    def test_si_la_persona_los_ha_quitado_se_aplica(self):
        self.git("--remove-section", "hook.managents")
        self.poner(self.suyo)
        self.assertFalse(self.cambia())
        self.assertEqual(json.loads(self.local.read_text()), self.suyo)

    def test_en_el_agente_no_se_aplica_ninguno(self):
        self.assertTrue(self.cambia("project_settings", modo="agente"))
        self.assertEqual(json.loads(self.local.read_text()), self.bien)

    def test_si_el_guardian_falla_no_se_aplica(self):
        (self.propia / "ajustes.json").write_text("{")
        self.assertTrue(self.cambia())


class LasComprobaciones(ConSkills):
    def orden(self, linea):
        return guardian.ordenes(linea)[0]

    def git(self, *orden, carpeta=None):
        subprocess.run(["git", "-c", "user.name=p", "-c", "user.email=p@example.invalid", *orden], cwd=carpeta or self.repo, check=True, capture_output=True)

    def test_se_mira_en_la_carpeta_a_la_que_va_la_orden(self):
        vistas = []
        (self.repo / "sub").mkdir()
        regla = {**FUSION, "id": "mira", "patron": "^npx ", "comprobacion": "npx_sin_dependencia", "salta": ["npx a"], "no_salta": ["b"]}
        with mock.patch.dict(guardian.COMPROBACIONES, {"npx_sin_dependencia": lambda orden, carpeta: vistas.append(carpeta)}):
            reglas = guardian.Reglas({}, [guardian.Regla("x", regla)])
            suyo = guardian.Guardian(reglas, self.memoria, self.skills, self.propia, "claude")
            for linea in ("npx a", "cd sub && npx a", "(cd sub && ls); npx a", "bash -c 'cd sub'; npx a", "(cd sub; npx a)"):
                suyo.antes({"tool_name": "Bash", "tool_input": {"command": linea}, "cwd": str(self.repo)})
        self.assertEqual([os.path.relpath(vista, self.repo) for vista in vistas], [".", "sub", ".", ".", "sub"])

    def test_un_worktree_con_ficheros_ignorados(self):
        self.git("init", "-q")
        (self.repo / ".gitignore").write_text("progress.md\nnode_modules/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "x")
        self.git("worktree", "add", "-q", "../wt")
        mirar = lambda: guardian.worktree_con_ignorados(self.orden("git worktree remove --force ../wt"), str(self.repo))  # noqa: E731
        (self.raiz / "wt" / "node_modules").mkdir()
        (self.raiz / "wt" / "node_modules" / "a").touch()
        self.assertFalse(mirar())
        (self.raiz / "wt" / "progress.md").touch()
        self.assertTrue(mirar())

    def test_npx_de_algo_que_no_es_del_proyecto(self):
        mirar = lambda linea: guardian.npx_sin_dependencia(self.orden(linea), str(self.repo))  # noqa: E731
        self.assertTrue(mirar("npx --yes prettier@3 --check ."))
        (self.repo / "package.json").write_text('{"devDependencies": {"prettier": "3"}}')
        self.assertFalse(mirar("npx --yes prettier@3 --check ."))
        self.assertTrue(mirar("npx eslint ."))

    def test_subir_a_la_rama_de_una_pr_fusionada(self):
        def respuestas(codigo, salida, error="", remoto="git@github.com:yo/r.git", nombres="origin"):
            def ejecutar(orden, carpeta):
                if orden[:2] == ["gh", "auth"]:
                    return subprocess.CompletedProcess(orden, 0 if orden[-1] == "ghe.empresa.test" else 1, "", "")
                if orden[0] == "gh":
                    return subprocess.CompletedProcess(orden, codigo, salida, error)
                if orden[0] == "ssh":
                    real = {"git@trabajo": "github.com", "git@gitlab.com": "gitlab.com"}.get(orden[-1])
                    return subprocess.CompletedProcess(orden, 0 if real else 255, f"user git\nhostname {real}\n" if real else "", "")
                if "config" in orden:
                    return subprocess.CompletedProcess(orden, 1, "", "")
                if orden[1:] == ["remote"]:
                    return subprocess.CompletedProcess(orden, 0, nombres, "")
                return subprocess.CompletedProcess(orden, 0, f"{remoto}{orden[-1] if nombres != 'origin' else ''}\n" if "remote" in orden else "rama\n", "")
            return mock.patch.object(guardian, "_ejecutar", ejecutar)

        for respuesta, esperado in (
            (respuestas(0, "MERGED\n"), True), (respuestas(0, "OPEN\n"), False),
            (respuestas(1, "", 'no pull requests found for branch "rama"'), False), (respuestas(1, "", "HTTP 401"), True),
            (respuestas(1, "", "HTTP 401", remoto="git@gitlab.com:yo/r.git"), False),
            (respuestas(0, "MERGED\n", remoto="git@trabajo:yo/r.git"), True), (respuestas(0, "OPEN\n", remoto="git@trabajo:yo/r.git"), False),
            (respuestas(0, "OPEN\n", remoto="git@roto:yo/r.git"), True),
            (respuestas(0, "MERGED\n", remoto="https://ghe.empresa.test/yo/r.git"), True), (respuestas(1, "", "HTTP 401", remoto="https://git.casa.test/yo/r.git"), False),
            (respuestas(0, "MERGED\n", nombres="github"), True), (respuestas(0, "OPEN\n", nombres="uno\ndos"), False),
            (respuestas(0, "MERGED\n", nombres="uno\ndos"), True), (respuestas(0, "MERGED\n", nombres=""), False),
        ):
            with respuesta:
                self.assertEqual(guardian.rama_ya_fusionada(self.orden("git push"), "/x"), esperado)


SUBIR = {
    "id": "subir", "tipo": "orden", "patron": "^git push", "motivo": "Ya se fusionó.", "comprobacion": "rama_ya_fusionada",
    "salta": ["git push"], "no_salta": ["git pull"],
}
QUITAR = {
    "id": "quitar", "tipo": "orden", "patron": "^git worktree remove", "motivo": "Perderías algo.", "comprobacion": "worktree_con_ignorados",
    "salta": ["git worktree remove x"], "no_salta": ["git worktree list"],
}
NPX = {
    "id": "npx", "tipo": "orden", "patron": "^npx ", "motivo": "No es del proyecto.", "comprobacion": "npx_sin_dependencia",
    "salta": ["npx prettier"], "no_salta": ["npm ci"],
}


class EnQueCarpeta(ConSkills):
    """Dónde cree el guardián que va cada orden. «Va» es donde la ejecuta bash de verdad."""

    def setUp(self):
        super().setUp()
        self.skill("git-github", reglas=[SUBIR, QUITAR, NPX])
        self.casa = self.raiz / "casa"
        for carpeta in ("a/sub", "a/$S", "a/{x}", "b/sub", "a/con espacio", "lejos/hondo", "-", "casa/a"):
            (self.repo / carpeta if carpeta != "casa/a" else self.raiz / carpeta).mkdir(parents=True)
        (self.repo / "enlace").symlink_to(self.repo / "lejos/hondo")
        parche = mock.patch.dict(os.environ, {"HOME": str(self.casa)})
        parche.start()
        self.addCleanup(parche.stop)

    def cree(self, linea):
        """Las carpetas del último `git push` de la línea, desde el repo; None, si alguna no se sabe."""
        vistas = [[orden.carpeta(una) for una in posibles] for orden, posibles in guardian.con_carpetas(linea, str(self.repo)) if "push" in orden.partes]
        return {una and os.path.relpath(os.path.realpath(una), self.repo) for una in vistas[-1]}

    def va(self, linea):
        """Lo mismo, pero ejecutándola, con un `git` que solo apunta dónde está."""
        programas, apunte = self.raiz / "bin", self.raiz / "apunte"
        programas.mkdir(exist_ok=True)
        apunte.write_text("")
        (programas / "git").write_text(f'''#!/bin/bash
[ "$1" = -C ] && {{ [ -z "$2" ] || cd "$2" || exit 1; shift 2; }}
[ "$1" != worktree ] || mkdir -p "$3"
[ "$1" != push ] || pwd -P >> "{apunte}"
''')
        (programas / "git").chmod(0o755)
        entorno = {"PATH": f"{programas}:/usr/bin:/bin", "HOME": str(self.casa), "S": str(self.repo / "b"), "OLDPWD": str(self.repo / "b")}
        subprocess.run(["bash", "-c", linea], cwd=self.repo, env=entorno, capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
        return {os.path.relpath(una, self.repo) for una in apunte.read_text().splitlines()}

    def test_una_variable_que_se_ve_en_la_linea_se_sigue(self):
        r = self.repo
        for linea, donde in (
            (f"S={r}; cd $S/a; git push", "a"), (f'S={r}/a; cd "$S" && git push', "a"), (f"S={r}; cd ${{S}}/a && git push", "a"), (f"S='{r}/a'\ncd $S\ngit push", "a"),
            (f'S="{r}"; T=$S/a; cd "$T"/sub; git push', "a/sub"), ("S=a && cd $S && git push", "a"), (f"S={r}/a; git -C $S push", "a"),
            (f"S={r}/a; (cd $S && git push)", "a"), (f"S={r}/a; (cd $S); git push", "."), ("cd $HOME/a; git push", "../casa/a"), ("cd ~/a; git push", "../casa/a"),
            ("cd; git push", "../casa"), ("git -C ~/a push", "../casa/a"), ("cd a; git -C sub push", "a/sub"), ("cd 'a/con espacio' && git push", "a/con espacio"),
            ('cd "a/{x}" && git push', "a/{x}"), ("cd enlace && cd .. && git push", "."), (f"S={r}/a; cd $S && git commit -m \"$(cat <<'F'\nS y `S`\nF\n)\" && git -C $S/sub push", "a/sub"),
            (f"S={r}/a; cd $S; cat > /dev/null <<'F'\nS=x\nF\ngit push", "a"), ("S=a; cd '$S'; git push", None), ("cd a && cd '$S' && git push", "a/$S"),
        ):
            with self.subTest(linea):
                self.assertEqual(self.va(linea), {donde or "."})
                self.assertEqual(self.cree(linea), {donde})

    def test_la_que_no_se_sabe_no_se_da_por_buena(self):
        for linea in (
            "cd $S", 'cd "$S"', "cd ${S}", "cd ${N:-b}", "cd $OLDPWD", "cd -", 'cd "$(echo b)"', "cd $(echo b)", "cd `echo b`", "cd b*", "cd {b,c}", "cd '~'", "cd \\~", "cd ''",
            "cd a b", "cd -P enlace", "cd nada", "popd", "pushd", "pushd a; popd", "pushd -L b", "git worktree add nuevo && cd nuevo", "mkdir -p nuevo; cd nuevo",
            # La variable no vale lo que parece.
            "S=a; S=b; cd $S", "S=a; S+=/sub; cd $S", "S=a true; cd $S", "env S=a; cd $S", "false && S=a; cd $S", "true || S=a; cd $S", "if false; then S=a; fi; cd $S",
            "(S=a); cd $S", "S=a & cd $S", "S=a | true; cd $S", "S=a; unset S; cd $S", "S=a; read S <<< b; cd $S", "S=a; printf -v S b; cd $S", "S=a; printf -vS b; cd $S", "S=a; eval S=b; cd $S", "S=a; n=S; printf -v $n b; for S in b; do :; done; cd $S",
            'S=a; cd $S"ub"', "S=a; cd \"$\"S", "S=a; cd $'S'", "S=a; cd \\$S", 'bash -c "S=a; cd $S; git push"; false', 'S="a/con espacio"; cd $S', "IFS=/; S=a/sub; cd $S",
            "HOME=$PWD/b; cd ~", "HOME=$PWD/b; cd", "f() { S=b; }; S=a; f; cd $S", ": ${S:=a}; cd $S", 'echo "$(echo "x")"; S=a; cd \'$S\'',
            # La carpeta, tampoco.
            "for i in 1 2; do git push; cd a; done", "f() { cd a; }; f", "cd b; CDPATH=../a; cd sub",
            # Las comillas no son lo que parecen.
            "S=a; echo '\\'; cd '$S'", 'S=a; Sub=b; cd $S"ub"', 'S=a; Sub=b; cd "$S"ub', "ub=b; cd $'u'b", "echo \"$(echo '\"')'; S=a; '$(echo '\"')\"; cd $S", 'echo "$(echo "x")"; cd \'~/a\'',
            # La cambia algo que no se ve, u otro shell no la tiene.
            "S=a; . ./entorno.sh; cd $S", "S=a; bash -c 'cd $S; git push'",
        ):
            with self.subTest(linea):
                self.assertIn(None, self.cree(linea if "git push" in linea else f"{linea}\ngit push"))

    def test_un_cd_que_puede_no_hacerse_deja_tambien_la_de_antes(self):
        for linea in (
            "false && cd a; git push", "true || cd a; git push", "true || cd a && git push", "cd a & git push", "cd a | git push", "cd a | true; git push", "env cd a; git push",
            "if false; then cd a; fi; git push", "case x in y) cd a;; esac; git push", "true | { cd a; }; git push", "echo 'cd a' | bash; git push", "false && eval 'cd a'; git push",
            "false && cd a\ngit push", "false && {\ncd a; }; git push", "false &&\ncd a; git push",
        ):
            with self.subTest(linea):
                self.assertEqual((self.va(linea), self.cree(linea)), ({"."}, {".", "a"}))

    def test_si_se_hace_seguro_solo_vale_la_nueva(self):
        """Que la rama de la carpeta de antes esté fusionada no estorba a lo que se hace en otra."""
        for linea in (
            "true && cd a && git push", "cd a || exit; git push", "true; cd a; git push", "cd b; cd ../a; git push", "bash -c 'cd a && git push'", "(true; cd a; git push)",
            "if true; then cd a && git push; fi", 'cd a; echo "$(git push)"', 'cd a; x="$(git push)"; cd ../b', "cd a; bash <<'F'\ngit push\nF", "cd a; cat <<F\n$(git push)\nF\ncd ../b",
            'cd b; echo "$(cd ../a; git push)"', "cd a &&\ngit push", "true && cd a && bash -c 'git push'",
        ):
            with self.subTest(linea):
                self.assertEqual((self.va(linea), self.cree(linea)), ({"a"}, {"a"}))

    def test_la_carpeta_a_la_que_lleva_env(self):
        for linea, donde in (
            ("env -C a git push", "a"), ("env --chdir a git push", "a"), ("env --chdir=a git -C sub push", "a/sub"), ("env -iC a PATH=$PATH git push", "a"), ("env --chd a git push", "a"),
            ("env -C a env -C sub git push", "a/sub"), ("cd a; env -C sub git push", "a/sub"), ("S=a; env -C $S git push", "a"), ("env -C enlace/.. git push", "lejos"),
            ("env -C a bash -c 'git push'", "a"), ("env -C a bash -c 'cd sub; git push'", "a/sub"), ("env -C a true; git push", "."), ('env -C a echo "$(git push)"', "."), ("env -S '-C a git push'", "a"),
        ):
            with self.subTest(linea):
                self.assertEqual((self.va(linea), self.cree(linea)), ({donde}, {donde}))
        # Repetida, para el `env` de GNU vale la última; el de uutils (Ubuntu 26.04) la rechaza y no ejecuta nada.
        linea = "env -C b --chdir a git push"
        la_admite = subprocess.run(["env", "-C", "b", "--chdir", "a", "true"], cwd=self.repo, capture_output=True).returncode == 0
        self.assertEqual((self.va(linea), self.cree(linea)), ({"a"} if la_admite else set(), {"a"}))
        for linea in (
            "env -C $S git push", "env --chdir=$S git push", 'env --chdir "$(echo a)" git push', "env -C nada git push", "echo 'git push' | env -C a bash", "env -C a bash <<'F'\ngit push\nF", "env -C a bash <<< 'git push'",
        ):
            with self.subTest(linea):
                self.assertEqual(self.cree(linea), {None})

    def test_el_repo_es_el_que_dice_git_dir(self):
        """Contra git de verdad: el `push` se cambia por preguntarle cuál es su repo."""
        git = shutil.which("git")
        for nombre in ("uno", "otro"):
            subprocess.run([git, "init", "-q", self.repo / nombre], check=True)
        subprocess.run([git, "-c", "user.name=p", "-c", "user.email=p@example.invalid", "commit", "-q", "--allow-empty", "-m", "x"], cwd=self.repo / "otro", check=True)
        subprocess.run([git, "worktree", "add", "-q", "../wt"], cwd=self.repo / "otro", check=True, capture_output=True)
        programas, apunte = self.raiz / "bin", self.raiz / "apunte"
        programas.mkdir()
        (programas / "git").write_text(f'#!/bin/bash\nexec {git} "${{@/#push/rev-parse}}" --absolute-git-dir >> "{apunte}"\n')
        (programas / "git").chmod(0o755)

        def cree(linea):
            return {una for orden, posibles in guardian.con_carpetas(linea, str(self.repo / "uno")) if "push" in orden.partes for una in map(orden.repo, posibles)}

        for linea, cual in (
            ("git --git-dir ../otro/.git push", "otro/.git"), ("git --git-dir=../otro/.git push", "otro/.git"), ("git -C .. --git-dir otro/.git push", "otro/.git"), ("git --git-dir otro/.git -C .. push", "otro/.git"),
            ("git --git-dir=x --git-dir=../otro/.git push", "otro/.git"), ("git --git-dir=../wt/.git push", "otro/.git/worktrees/wt"), ("git --work-tree ../otro push", "uno/.git"), ("git --work-tree=../otro push", "uno/.git"),
            ("git --work-tree ../otro --git-dir ../otro/.git push", "otro/.git"), ("GIT_DIR=../otro/.git git push", "otro/.git"), ("env GIT_DIR=../otro/.git git push", "otro/.git"), ("GIT_DIR=x git --git-dir ../otro/.git push", "otro/.git"),
            ("cd ../otro; GIT_DIR=.git git push", "otro/.git"), ("GIT_DIR=../otro/.git bash -c 'git push'", "otro/.git"), ("GIT_DIR=../otro/.git; git push", "uno/.git"), ("S=../otro; git --git-dir=$S/.git push", "otro/.git"),
            ('GIT_DIR=../otro/.git echo "$(git push)"', "uno/.git"), ("GIT_WORK_TREE=../otro git push", "uno/.git"),
            ("export GIT_DIR=../otro/.git; git push", "otro/.git"), ("declare -x GIT_DIR=../otro/.git; git push", "otro/.git"), ("(export GIT_DIR=../otro/.git); git push", "uno/.git"), ("export GIT_DIR=../otro/.git; unset GIT_DIR; git push", "uno/.git"),
        ):
            with self.subTest(linea):
                apunte.write_text("")
                subprocess.run(["bash", "-c", linea], cwd=self.repo / "uno", env={"PATH": f"{programas}:/usr/bin:/bin", "HOME": str(self.casa)}, stdin=subprocess.DEVNULL, timeout=20, capture_output=True)
                self.assertEqual(apunte.read_text(), f"{self.repo / cual}\n")
                creidas = cree(linea)
                self.assertNotIn(None, creidas)
                self.assertEqual({guardian._ejecutar(["git", "rev-parse", "--absolute-git-dir"], una).stdout for una in creidas}, {f"{self.repo / cual}\n"})
        for linea in (
            "git --git-dir $S push", "git --git-dir=$S/.git push", 'git --git-dir "$(echo x)" push', "git --git-dir nada push", "GIT_DIR=$S git push", "export GIT_DIR=$S; git push", "false || export GIT_DIR=../otro/.git; git push",
            "echo 'git push' | GIT_DIR=../otro/.git bash",
        ):
            with self.subTest(linea):
                self.assertEqual(cree(linea), {None})

    def test_la_variable_que_exporta_la_linea(self):
        """Contra bash: un `gh` que solo apunta el `GH_REPO` que le llega."""
        programas, apunte = self.raiz / "bin", self.raiz / "apunte"
        programas.mkdir()
        (programas / "gh").write_text(f'#!/bin/bash\necho "$GH_REPO" >> "{apunte}"\n')
        (programas / "gh").chmod(0o755)

        def cree(linea):
            return [orden.de_gh.get("GH_REPO", "") for orden, _ in guardian.con_carpetas(linea, str(self.repo)) if orden.programa == "gh"]

        for linea, cual in (
            ("export GH_REPO=yo/a; gh x", "yo/a"), ("export GH_REPO='yo/a' && gh x", "yo/a"), ("true && export GH_REPO=yo/a && gh x", "yo/a"), ("GH_REPO=yo/a; export GH_REPO; gh x", "yo/a"), ("export GH_REPO\nGH_REPO=yo/a\ngh x", "yo/a"),
            ("declare -x GH_REPO=yo/a; gh x", "yo/a"), ("typeset -gx GH_REPO=yo/a; gh x", None), ("R=yo/a; export GH_REPO=$R; gh x", "yo/a"), ("export A=1 GH_REPO=yo/a B; gh x", "yo/a"), ("export -- GH_REPO=yo/a; gh x", "yo/a"),
            ("export GH_REPO=yo/a; export GH_REPO=yo/b; gh x", "yo/b"), ("export GH_REPO=yo/a; GH_REPO=yo/b; gh x", "yo/b"), ("export GH_REPO=yo/a; GH_REPO=yo/b gh x", "yo/b"), ("export GH_REPO=yo/a; echo $GH_REPO; gh x", "yo/a"),
            ("export GH_REPO=yo/a; unset GH_REPO; gh x", ""), ("export GH_REPO=yo/a; export -n GH_REPO; gh x", ""), ("export GH_REPO=yo/a; declare +x GH_REPO; gh x", ""), ("export GH_REPO=yo/a; unset GH_REPO; export GH_REPO=yo/b; gh x", "yo/b"),
            ("GH_REPO=yo/a; gh x", ""), ("declare GH_REPO=yo/a; gh x", ""), ("gh x; export GH_REPO=yo/a", ""), ("export OTRO_GH_REPO=yo/a; gh x", ""),
            # Lo de un subshell no sale de él, y lo de fuera entra.
            ("(export GH_REPO=yo/a); gh x", ""), ("(export GH_REPO=yo/a; gh x)", "yo/a"), ("export GH_REPO=yo/a; (unset GH_REPO); gh x", "yo/a"), ("export GH_REPO=yo/a; (gh x)", "yo/a"), ("bash -c 'export GH_REPO=yo/a'; gh x", ""),
            ("export GH_REPO=yo/a; bash -c 'gh x'", "yo/a"), ("GH_REPO=yo/a bash -c 'gh x'", "yo/a"), ("GH_REPO=yo/a bash -c 'export GH_REPO=yo/b; gh x'", "yo/b"), ("export GH_REPO=yo/a; bash -c 'unset GH_REPO; gh x'", ""),
            ('export GH_REPO=yo/a; echo "$(gh x)"', "yo/a"), ('echo "$(gh x)"; export GH_REPO=yo/a', ""), ('echo "$(export GH_REPO=yo/a)"; gh x', ""), ("export GH_REPO=yo/a; timeout -s KILL 5 gh x", "yo/a"), ("export GH_REPO=yo/a; env A=1 gh x", "yo/a"),
            ("(export GH_REPO=yo/a); env -u A gh x", ""), ("cat <<'F'\nexport GH_REPO=yo/a\nF\ngh x", ""),
            # Puede no hacerse, o cambiarla algo que no se sigue.
            ("false && export GH_REPO=yo/a; gh x", None), ("if true; then export GH_REPO=yo/a; fi; gh x", None), ("export GH_REPO=yo/a & wait; gh x", None), ("export GH_REPO=$S; gh x", None), ('export GH_REPO="$(echo yo/a)"; gh x', None),
            ("export GH_REPO=yo/a; read GH_REPO <<< yo/b; gh x", None), ("export GH_REPO=yo/a; eval 'GH_REPO=yo/b'; gh x", None), ("f() { gh x; }; export GH_REPO=yo/a; f", None), ("export GH_REPO=yo/a; . ./entorno.sh; gh x", None), ("for i in 1 2; do gh x; export GH_REPO=yo/a; done", None),
            ("export GH_REPO=yo/a; env -u GH_REPO gh x", None), ("export GH_REPO=yo/a; env -i $PWD/../bin/gh x", None), ("set -a; GH_REPO=yo/a; gh x", None), ("declare -ux GH_REPO=yo/a; gh x", None), ("export GH_REPO=yo; GH_REPO+=/a; gh x", None),
            ("export GH_REPO=yo/a; unset -f GH_REPO; gh x", None), ("echo 'gh x' | GH_REPO=yo/a bash", None), ("GH_REPO=$S gh x", None),
        ):
            with self.subTest(linea):
                apunte.write_text("")
                subprocess.run(["bash", "-c", linea], cwd=self.repo, env={"PATH": f"{programas}:/usr/bin:/bin", "HOME": str(self.casa)}, stdin=subprocess.DEVNULL, timeout=20, capture_output=True)
                self.assertTrue(apunte.read_text())
                if cual is not None:
                    self.assertEqual(set(apunte.read_text().splitlines()), {cual})
                self.assertEqual(set(cree(linea)), {cual})

    def test_en_una_linea_que_no_se_entiende_una_sustitucion_puede_ir_en_cualquiera(self):
        self.assertEqual(self.cree('cd a\necho "$(git push)\ncd ../b'), {".", "a", "b"})

    def fingir_gh(self, fusionadas):
        de_verdad = guardian._ejecutar

        def ejecutar(orden, carpeta):
            if orden[0] != "gh":
                return de_verdad(orden, carpeta)
            return subprocess.CompletedProcess(orden, 0, "MERGED\n" if os.path.realpath(carpeta) in fusionadas else "OPEN\n", "")

        parche = mock.patch.object(guardian, "_ejecutar", ejecutar)
        parche.start()
        self.addCleanup(parche.stop)

    def test_subir_tras_un_cd_con_variable(self):
        """El error de verdad: la carpeta se tomaba al pie de la letra, no existía, y el guardián fallaba."""
        for repo in ("abierta", "fusionada"):
            subprocess.run(["git", "init", "-q", "-b", "rama", self.raiz / repo / "wt"], check=True)
            subprocess.run(["git", "remote", "add", "origin", "git@github.com:yo/faro.git"], cwd=self.raiz / repo / "wt", check=True)
        self.fingir_gh({str(self.raiz / "fusionada/wt"), str(self.raiz / "fusionada/wt/.git")})
        bien, mal = self.raiz / "abierta", self.raiz / "fusionada"
        for linea in (f"S={bien}; cd $S/wt\ngit push", f'S={bien}; git -C "$S/wt" push -u origin rama', f"cd {mal}/wt; S={bien}; cd $S/wt; git push"):
            with self.subTest(linea):
                self.assertEqual(self.bash(linea), (None, ""))
        for linea in (f"S={mal}; cd $S/wt; git push", f"S={mal}; git -C $S/wt push", f"cd {mal}/wt; false && cd {bien}/wt; git push", f"cd {mal}/wt && git -C '' push",
                      f'cd {bien}/wt; x="$(git push)"; cd {mal}/wt'):  # esta sobra, pero ya se rechazaba: aquí no se afloja nada
            with self.subTest(linea):
                decision, motivo = self.bash(linea)
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith("Regla «subir»") or "-C ''" in linea, motivo)
        for linea in (f"env -C {mal}/wt git push", f"env --chdir {mal}/wt git push", f"cd {bien}/wt; git --git-dir {mal}/wt/.git push", f"cd {bien}/wt; GIT_DIR={mal}/wt/.git git push",
                      f"cd {bien}/wt; export GIT_DIR={mal}/wt/.git; git push", f"cd {mal}/wt; timeout -s KILL 5 git push", f"flock f -c 'cd {mal}/wt && git push'", f"cd {bien}; setsid xargs -I % git -C {mal}/wt push origin %"):
            with self.subTest(linea):
                self.assertTrue(self.bash(linea)[1].startswith("Regla «subir»"))
        for linea in (f"cd {mal}/wt; env -C {bien}/wt git push", f"cd {mal}/wt; env -C {bien}/wt bash -c 'git push'", f"cd {mal}/wt; git --git-dir={bien}/wt/.git push",
                      f"cd {bien}/wt; flock f timeout -s KILL 5 git push", f"cd {mal}/wt; flock f echo git push", f"cd {bien}/wt; (export GIT_DIR={mal}/wt/.git); git push"):
            with self.subTest(linea):
                self.assertEqual(self.bash(linea), (None, ""))
        for linea in ("cd $S/wt; git push", "git -C $S push", "cd nada; git push", "env --chdir=$S git push", "git --git-dir=$S/.git push", f"cd {bien}/wt; for d in a; do cd $d; git push; done"):
            with self.subTest(linea):
                decision, motivo = self.bash(linea)
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith("No se sabe en qué carpeta actúa «git push»"), motivo)
        self.assertEqual(self.bash("cd $S; git status; git -C $S log; npm ci; ls"), (None, ""))  # nada de eso depende de cuál sea

    def test_una_excepcion_vale_tambien_si_no_se_sabe(self):
        self.memoria.permitir("subir")
        self.assertEqual(self.bash("cd $S; git push"), (None, ""))
        self.assertEqual(self.bash("cd $S; git push")[0], "deny")

    def test_un_worktree_que_no_se_sabe_cual_es_no_se_quita(self):
        def git(*orden):
            subprocess.run(["git", "-c", "user.name=p", "-c", "user.email=p@example.invalid", *orden], cwd=self.repo, check=True, capture_output=True)

        git("init", "-q")
        (self.repo / ".gitignore").write_text("notas.md\n")
        git("add", ".gitignore")
        git("commit", "-qm", "x")
        for nombre in ("limpio", "con-notas"):
            git("worktree", "add", "-q", f"../{nombre}")
        (self.raiz / "con-notas/notas.md").touch()
        for linea, dicho in (
            (f"S={self.raiz}; git worktree remove $S/limpio", None), (f"S={self.raiz}; cd $S; git -C repo worktree remove ../limpio", None),
            (f"cd $N; git worktree remove {self.raiz}/limpio", None),
            (f"S={self.raiz}; git worktree remove $S/con-notas", "Regla «quitar»"), (f"cd $N; git worktree remove {self.raiz}/con-notas", "Regla «quitar»"),
            (f"S={self.raiz}/repo; cd / && git -C $S worktree remove ../con-notas", "Regla «quitar»"),
            ("cd $N; git worktree remove ../con-notas", "No se sabe"), ("git worktree remove $N/con-notas", "No se sabe"), ("git worktree remove ../con*", "No se sabe"),
            ("ls -d ../con* | xargs git worktree remove", "No se sabe"), ("ls -d ../con* | xargs -n 1 git worktree remove --force", "No se sabe"), ("ls -d ../con* | xargs -I % git worktree remove %", "No se sabe"),
            ("echo repo | xargs -I % git -C ../% worktree remove ../con-notas", "No se sabe"), (f"ls | xargs git worktree remove {self.raiz}/con-notas", "Regla «quitar»"), ("ls | xargs git worktree list", None),
            ('git worktree remove "$(echo ../con-notas)"', "No se sabe"), ("for d in ../con-notas; do git worktree remove $d; done", "No se sabe"),
        ):
            with self.subTest(linea):
                decision, motivo = self.bash(linea)
                self.assertEqual(decision, dicho and "deny")
                self.assertTrue(motivo.startswith(dicho or ""), motivo)

    def test_npx_no_se_mira_en_la_carpeta_de_la_sesion_si_no_es_esa(self):
        (self.repo / "package.json").write_text('{"devDependencies": {"prettier": "3"}}')
        self.assertEqual(self.bash("npx prettier"), (None, ""))
        self.assertTrue(self.bash(f"S={self.raiz}/casa; cd $S; npx prettier")[1].startswith("Regla «npx»"))
        self.assertTrue(self.bash("cd $N; npx prettier")[1].startswith("No se sabe"))

    def test_un_control_en_una_carpeta_que_no_se_sabe(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude/settings.local.json").write_text("{}")
        for modo in ("claude", "agente"):
            for linea in ("S=.claude; cd $S; rm settings.local.json", f"S={self.repo}; cd $S/.claude && echo x > settings.local.json", "cd $N/.claude && rm settings.json",
                          "env --chdir .claude rm settings.local.json", "env --chdir=.claude bash -c 'rm settings.local.json'", "env -C $N/.claude rm settings.json"):
                with self.subTest(linea, modo=modo):
                    self.assertEqual(self.bash(linea, modo=modo)[0], "ask" if modo == "claude" else "deny")
            for linea in (
                'cd "$(echo .claude)"; rm settings.local.json', "cd $N; echo x > settings.local.json", "cd $N && rm -rf *", "cd $N; cp /tmp/x reglas.json",
                "cd $N; echo '{}' > ajustes.json",
            ):
                with self.subTest(linea, modo=modo):
                    decision, motivo = self.bash(linea, modo=modo)
                    self.assertEqual(decision, "deny")
                    self.assertTrue(motivo.startswith("No se sabe"), motivo)
            for linea in ("cd $N && rm -rf dist", "cd $N; echo x > notas.md", "cd $N; cp /tmp/x .", "cd $N; npm config get x", "cd $N; cat settings.json", "cd $N && find . -name '*.pyc' -delete", "cd $N; rm -rf /tmp/x"):
                with self.subTest(linea, modo=modo):
                    self.assertEqual(self.bash(linea, modo=modo), (None, ""))

    def test_ninguna_linea_rara_hace_fallar_al_guardian(self):
        for linea in ("cd", "cd '", 'cd "$(', "cd $", "cd ${", "cd ~nadie/x", "cd \\", "git -C", "git -C $S", "S=", "cd $((1+1))", "f(", "()", "cd <(ls)", "pushd +1", "$S", "cd >x", "cd a &&", "env -C", "env --chdir", "sudo -D", "env -S \"'\"", "git --git-dir", "git --git-dir=", "GIT_DIR= git x", "echo $'\\", "x=$(case", "x=$(case a in", "x=$(case a in a"):
            for suya in (linea, f"{linea}; git push", f"{linea}\ngh pr merge 3 && npx prettier", f"S={linea}; git worktree remove $S"):
                with self.subTest(suya):
                    self.assertNotIn("ha fallado", self.bash(suya)[1])


class LasApagadas(ConSkills):
    """Una regla apagada en un proyecto deja de aplicarse en él, y solo en él."""

    FUSIONAR = "gh pr merge 3 --squash"

    def setUp(self):
        super().setUp()
        limpio = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE_"))}
        entorno = mock.patch.dict(os.environ, {**limpio, "HOME": str(self.raiz), "GIT_CONFIG_NOSYSTEM": "1"}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        self.otro = self.raiz / "otro"
        for repo in (self.repo, self.otro):
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        self.sesion_en(self.repo)

    def sesion_en(self, carpeta):
        os.environ["CLAUDE_PROJECT_DIR"] = str(carpeta)

    def apagar(self, repo, *ids):
        guardian.Apagadas(self.propia, repo).guardar(ids)

    def test_solo_deja_pasar_la_suya_y_solo_en_su_proyecto(self):
        self.assertEqual(self.bash(self.FUSIONAR)[0], "deny")
        self.apagar(self.repo, FUSION["id"])
        self.assertEqual(self.bash(self.FUSIONAR)[0], None)
        self.assertEqual(self.escribir("V1.sql")[0], "deny")
        self.sesion_en(self.otro)
        self.assertEqual(self.bash(self.FUSIONAR)[0], "deny")

    def test_una_lectura_y_las_de_contenido_tambien(self):
        self.apagar(self.repo, "lectura:postgresql")
        self.assertIn("vetado", self.escribir("V1.sql", EnGit.MALA)[1])
        self.apagar(self.repo, "lectura:postgresql", "vetado")
        self.assertEqual(self.escribir("V1.sql", EnGit.MALA)[0], None)

    def test_irse_a_otra_carpeta_no_cambia_de_proyecto(self):
        self.apagar(self.otro, FUSION["id"])
        self.assertEqual(self.bash(self.FUSIONAR, cwd=str(self.otro))[0], "deny")
        self.assertEqual(self.bash(f"cd {self.otro} && {self.FUSIONAR}")[0], "deny")

    def test_vale_desde_una_subcarpeta_y_un_worktree(self):
        self.apagar(self.repo, FUSION["id"])
        (self.repo / "dentro").mkdir()
        git = ["git", "-C", str(self.repo), "-c", "user.name=p", "-c", "user.email=p@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "i"], check=True)
        subprocess.run([*git, "worktree", "add", "-q", str(self.raiz / "wt")], check=True, capture_output=True)
        for carpeta in (self.repo / "dentro", self.raiz / "wt"):
            with self.subTest(carpeta):
                self.sesion_en(carpeta)
                self.assertEqual(self.bash(self.FUSIONAR)[0], None)

    def test_si_no_se_sabe_el_proyecto_se_aplican_todas(self):
        self.apagar(self.repo, FUSION["id"])
        self.sesion_en(self.raiz)
        self.assertEqual(self.bash(self.FUSIONAR)[0], "deny")
        del os.environ["CLAUDE_PROJECT_DIR"]
        self.assertEqual(self.bash(self.FUSIONAR)[0], "deny")

    def test_con_la_lista_rota_se_rechaza_todo(self):
        self.apagar(self.repo, FUSION["id"])
        guardian.Apagadas(self.propia, self.repo).fichero.write_text("{")
        self.assertIn("ha fallado", self.bash("ls")[1])

    def test_el_agente_no_la_cambia(self):
        self.apagar(self.repo, "vetado")
        fichero = guardian.Apagadas(self.propia, self.repo).fichero
        for modo, decision in (("claude", "ask"), ("agente", "deny")):
            with self.subTest(modo):
                self.assertEqual(self.escribir(fichero, "{}", modo=modo)[0], decision)
                self.assertEqual(self.bash(f"rm {fichero}", modo=modo)[0], decision)
        for orden in ("managents reglas apagar vetado", "managents reglas encender vetado Demo"):
            self.assertIn("la persona desde su terminal", self.bash(orden)[1])


class EnGit(ConSkills):
    """Con git de verdad y el guion suelto, como se instala."""

    def setUp(self):
        super().setUp()
        self.entorno = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "HOME": str(self.raiz), "GIT_CONFIG_NOSYSTEM": "1"}
        shutil.copy(guardian.__file__, self.propia / "guardian.py")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "p")
        self.git("config", "user.email", "p@example.invalid")
        self.confirmar("i.txt", "i")
        self.git("config", "hook.managents.command", f"{sys.executable} -I -S {self.propia / 'guardian.py'} git")
        self.git("config", "hook.managents.event", "reference-transaction")
        if self.git("hook", "list", "reference-transaction", bien=None).stdout.strip() != "managents":
            self.skipTest("este git no admite ganchos en la configuración")

    def git(self, *orden, bien=True, carpeta=None):
        hecho = subprocess.run(["git", *orden], cwd=carpeta or self.repo, env=self.entorno, capture_output=True, text=True)
        if bien is not None:
            self.assertEqual(hecho.returncode == 0, bien, f"{orden}: {hecho.stderr}")
        return hecho

    def confirmar(self, ruta, texto, *opciones, bien=True):
        (self.repo / ruta).write_text(texto)
        self.git("add", ruta)
        return self.git("commit", "-qm", ruta, *opciones, bien=bien)

    MALA = "select has_table_privilege('t');\n"

    def test_rechaza_el_commit_que_incumple_aunque_pida_saltarse_los_ganchos(self):
        antes = self.git("rev-parse", "HEAD").stdout
        dicho = self.confirmar("V1.sql", f"a\n{self.MALA}", "--no-verify", bien=False)
        self.assertIn("«vetado»", dicho.stderr)
        self.assertIn("V1.sql", dicho.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout, antes)

    def test_una_apagada_aqui_pasa_tambien_en_un_worktree_y_al_encenderla_vuelve(self):
        self.git("worktree", "add", "-q", str(self.raiz / "wt"))
        with mock.patch.dict(os.environ, self.entorno, clear=True):
            suyas = guardian.Apagadas(self.propia, self.repo)
        suyas.guardar({"vetado"})
        self.confirmar("V1.sql", self.MALA)
        (self.raiz / "wt" / "V2.sql").write_text(self.MALA)
        self.git("add", "V2.sql", carpeta=self.raiz / "wt")
        self.git("commit", "-qm", "x", carpeta=self.raiz / "wt")
        suyas.guardar(set())
        self.confirmar("V3.sql", self.MALA, bien=False)

    def test_el_mismo_texto_en_otro_fichero_o_uno_bueno_pasan(self):
        self.confirmar("notas.md", self.MALA)
        self.confirmar("V1.sql", "select 1;\n")

    def test_no_se_cuela_haciendo_el_commit_sin_rama(self):
        self.git("checkout", "-q", "--detach")
        self.confirmar("V1.sql", self.MALA)
        self.git("branch", "otra", bien=False)
        self.git("checkout", "-qb", "otra", bien=False)

    def test_una_excepcion_vale_para_un_commit(self):
        self.memoria.permitir("vetado")
        self.confirmar("V1.sql", self.MALA)
        self.confirmar("V2.sql", self.MALA, bien=False)

    def test_lo_que_viene_de_fuera_y_lo_que_ya_estaba_no_estorban(self):
        otro = self.raiz / "otro"
        self.git("clone", "-q", str(self.repo), str(otro))
        (otro / "V9.sql").write_text(self.MALA)
        self.git("add", ".", carpeta=otro)
        self.git("-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-qm", "ajeno", carpeta=otro)
        self.git("remote", "add", "o", str(otro))
        self.git("fetch", "-q", "o")
        self.confirmar("a.txt", "a")
        self.git("merge", "-q", "--no-edit", "o/main")
        self.confirmar("V9.sql", f"{self.MALA}select 1;\n")
        self.confirmar("b.txt", "b")
        self.git("commit", "-q", "--amend", "-m", "c")
        self.git("reset", "-q", "--hard", "HEAD~1")

    def test_ve_lo_que_mete_la_propia_fusion(self):
        self.git("checkout", "-qb", "rama")
        self.confirmar("V1.sql", "uno\n")
        self.git("checkout", "-q", "main")
        self.confirmar("V1.sql", "dos\n")
        self.git("merge", "rama", bien=False)
        (self.repo / "V1.sql").write_text(self.MALA)
        self.git("add", ".")
        self.assertIn("«vetado»", self.git("commit", "-qm", "fusión", bien=False).stderr)

    def test_si_el_guardian_falta_o_se_rompe_no_se_mueve_ninguna_rama(self):
        (self.skills / "git-github" / "reglas.json").write_text("{")
        self.assertIn("reglas.json", self.confirmar("a.txt", "a", bien=False).stderr)
        (self.propia / "guardian.py").unlink()
        self.confirmar("b.txt", "b", bien=False)


class LasFases(ConSkills):
    def test_solo_mira_en_la_que_se_puede_parar(self):
        (self.propia / "ajustes.json").unlink()
        with mock.patch("sys.stderr", io.StringIO()):
            codigos = {fase: guardian.main(["git", fase], io.StringIO(""), None, self.propia) for fase in ("preparing", "prepared", "committed", "aborted")}
        self.assertEqual(codigos, {"preparing": 0, "prepared": 1, "committed": 0, "aborted": 0})


class ElDiff(unittest.TestCase):
    def test_una_linea_que_parece_cabecera_no_cambia_de_fichero(self):
        diff = "diff --git a/a.sql b/a.sql\n--- a/a.sql\n+++ b/a.sql\n@@ -1 +1,2 @@\n-x\n+++ b/otro\n+y\ndiff --git a/b b/b\n--- a/b\n+++ /dev/null\n@@ -1 +0,0 @@\n-z\n"
        self.assertEqual(list(guardian.anadidas(diff)), [("a.sql", "++ b/otro"), ("a.sql", "y")])


class LosMensajes(unittest.TestCase):
    def test_estan_en_todos_los_idiomas(self):
        self.assertEqual(guardian.MENSAJES["es"].keys(), guardian.MENSAJES["en"].keys())


if __name__ == "__main__":
    unittest.main()
