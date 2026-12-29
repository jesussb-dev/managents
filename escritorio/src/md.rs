//! El Markdown de la bóveda, con las mismas reglas que `managents/web/md.js`. Aquí solo se entiende; lo pinta `notas.rs`.
//! Nada de lo que viene de las notas se interpreta como marcado: el texto se escapa antes de dárselo a Pango.

use gtk::glib;

#[derive(Debug, Clone, PartialEq)]
pub enum Bloque {
    Parrafo(String),
    Titulo(usize, String),
    Codigo(String),
    /// Si empieza con números, y sus elementos.
    Lista(bool, Vec<Elemento>),
    Tabla {
        cabecera: Vec<String>,
        filas: Vec<Vec<String>>,
    },
}

/// Un elemento de una lista. `nivel`: de 0 a `NIVEL_MAXIMO`. `numero`: ninguno si va con guion.
#[derive(Debug, Clone, PartialEq)]
pub struct Elemento {
    pub nivel: usize,
    pub numero: Option<u32>,
    pub texto: String,
}

/// Lo que va entre `abre` y `cierra` al principio del texto, si no está vacío ni lleva nada de `sin`.
fn entre<'a>(texto: &'a str, abre: &str, cierra: &str, sin: &[char]) -> Option<(&'a str, &'a str)> {
    let dentro = texto.strip_prefix(abre)?;
    let fin = dentro.find(cierra)?;
    let contenido = &dentro[..fin];
    (!contenido.is_empty() && !contenido.contains(sin) && !contenido.contains('\n'))
        .then(|| (contenido, &dentro[fin + cierra.len()..]))
}

/// Código, negrita, cursiva y enlaces, como marcado de Pango. De un enlace queda su texto.
pub fn en_linea(texto: &str) -> String {
    let mut hecho = String::new();
    let mut llano = String::new();
    let mut resto = texto;
    while let Some(primero) = resto.chars().next() {
        let hallado = match primero {
            '`' => entre(resto, "`", "`", &[])
                .map(|(dentro, sigue)| (format!("<span font_family=\"JetBrains Mono, JetBrainsMono Nerd Font, Noto Sans Mono, monospace\" size=\"10.5pt\" color=\"#b6bfe0\">{}</span>", glib::markup_escape_text(dentro)), sigue)),
            '*' => entre(resto, "**", "**", &['*'])
                .map(|(dentro, sigue)| (format!("<b>{}</b>", glib::markup_escape_text(dentro)), sigue))
                .or_else(|| {
                    let (dentro, sigue) = entre(resto, "*", "*", &[])?;
                    (!dentro.starts_with(char::is_whitespace)).then(|| (format!("<i>{}</i>", glib::markup_escape_text(dentro)), sigue))
                }),
            '[' => entre(resto, "[[", "]]", &[']'])
                .map(|(dentro, sigue)| {
                    let (destino, alias) = dentro.split_once('|').unwrap_or((dentro, ""));
                    let visto = if alias.is_empty() { destino.rsplit('/').next().unwrap_or(destino) } else { alias };
                    (glib::markup_escape_text(visto).to_string(), sigue)
                })
                .or_else(|| {
                    let (visto, sigue) = entre(resto, "[", "]", &[])?;
                    let (_, sigue) = entre(sigue, "(", ")", &[])?;
                    Some((glib::markup_escape_text(visto).to_string(), sigue))
                }),
            _ => None,
        };
        match hallado {
            Some((marcado, sigue)) => {
                hecho += &glib::markup_escape_text(&std::mem::take(&mut llano));
                hecho += &marcado;
                resto = sigue;
            }
            None => {
                llano.push(primero);
                resto = &resto[primero.len_utf8()..];
            }
        }
    }
    hecho + &glib::markup_escape_text(&llano)
}

const DENTRO: usize = 2; // columnas de más con las que un elemento cuelga del de arriba
const NIVEL_MAXIMO: usize = 5; // el mismo que en la web

/// Columnas de una sangría: un tabulador llega hasta el siguiente múltiplo de cuatro.
fn columnas(blancos: &str) -> usize {
    blancos.chars().fold(0, |ancho, c| if c == '\t' { ancho + 4 - ancho % 4 } else { ancho + 1 })
}

/// (sangría en columnas, su número si lo lleva, contenido) si la línea es un elemento de lista.
fn elemento(linea: &str) -> Option<(usize, Option<u32>, &str)> {
    let sin_sangria = linea.trim_start();
    let sangria = columnas(&linea[..linea.len() - sin_sangria.len()]);
    let cifras = sin_sangria.len() - sin_sangria.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let (numero, resto) = match cifras {
        0 => (None, sin_sangria.strip_prefix(['-', '*'])?),
        _ => (Some(sin_sangria[..cifras].parse().unwrap_or(u32::MAX)), sin_sangria[cifras..].strip_prefix('.')?),
    };
    resto.starts_with(char::is_whitespace).then(|| (sangria, numero, resto.trim_start()))
}

/// Nivel y número de un elemento. `abiertos`, los de encima de los que puede colgar (sangría y número), queda al día: el
/// nivel lo dan ellos y no la sangría, que cada nota escribe a su manera.
fn colocar(abiertos: &mut Vec<(usize, Option<u32>)>, sangria: usize, escrito: Option<u32>) -> (usize, Option<u32>) {
    let mut hermano = None;
    while let Some(ultimo) = abiertos.pop_if(|(suya, _)| sangria < *suya + DENTRO) {
        hermano = ultimo.1;
    }
    let numero = escrito.map(|escrito| hermano.map_or(escrito, |suyo| suyo.saturating_add(1)));
    abiertos.push((sangria, numero));
    ((abiertos.len() - 1).min(NIVEL_MAXIMO), numero)
}

/// Los elementos de primer nivel, con sus líneas de continuación unidas, y las sublistas de cada uno, como Markdown.
/// `None` si el texto no es solo una lista.
pub fn elementos_de_lista(texto: &str) -> Option<Vec<(String, String)>> {
    let mut elementos: Vec<(String, String)> = Vec::new();
    for linea in texto.lines().filter(|linea| !linea.trim().is_empty()) {
        match elemento(linea) {
            Some((sangria, _, contenido)) if sangria < DENTRO => elementos.push((contenido.into(), String::new())),
            suyo if linea.starts_with(char::is_whitespace) => {
                let (texto, debajo) = elementos.last_mut()?;
                if suyo.is_some() || !debajo.is_empty() {
                    *debajo += linea;
                    debajo.push('\n');
                } else {
                    texto.push(' ');
                    *texto += linea.trim();
                }
            }
            _ => return None,
        }
    }
    (!elementos.is_empty()).then_some(elementos)
}

fn celdas(fila: &str) -> Vec<String> {
    let fila = fila.trim();
    let fila = fila.strip_prefix('|').unwrap_or(fila);
    fila.strip_suffix('|').unwrap_or(fila).split('|').map(|celda| celda.trim().into()).collect()
}

/// Los comentarios HTML los quita el servidor: un `<!--` que llegue hasta aquí es texto.
pub fn bloques(texto: &str) -> Vec<Bloque> {
    let lineas: Vec<&str> = texto.lines().collect();
    let mut hechos = Vec::new();
    let mut parrafo: Vec<&str> = Vec::new();
    let mut abiertos = Vec::new(); // una línea en blanco no los cierra: lo hace un texto sin sangría
    let mut i = 0;
    let es_valla = |linea: &str| linea.trim_start().starts_with("```");
    let es_tabla = |linea: &str| linea.trim_start().starts_with('|');
    while i < lineas.len() {
        let linea = lineas[i];
        let almohadillas = linea.len() - linea.trim_start_matches('#').len();
        let titulo = (1..=6).contains(&almohadillas) && linea[almohadillas..].starts_with(char::is_whitespace);
        let especial = es_valla(linea) || titulo || es_tabla(linea) || elemento(linea).is_some();
        if (especial || linea.trim().is_empty()) && !parrafo.is_empty() {
            hechos.push(Bloque::Parrafo(std::mem::take(&mut parrafo).join(" ")));
        }
        if linea.starts_with(|c: char| !c.is_whitespace()) && elemento(linea).is_none() {
            abiertos.clear();
        }
        if es_valla(linea) {
            let hasta = lineas[i + 1..].iter().position(|l| es_valla(l)).map_or(lineas.len(), |n| i + 1 + n);
            hechos.push(Bloque::Codigo(lineas[i + 1..hasta].join("\n")));
            i = hasta + 1;
        } else if titulo {
            hechos.push(Bloque::Titulo(almohadillas, linea[almohadillas..].trim().into()));
            i += 1;
        } else if es_tabla(linea) {
            let hasta = lineas[i..].iter().position(|l| !es_tabla(l)).map_or(lineas.len(), |n| i + n);
            let mut filas: Vec<Vec<String>> = lineas[i..hasta].iter().map(|l| celdas(l)).collect();
            let con_cabecera = hasta - i > 1 && lineas[i + 1].chars().all(|c| c.is_whitespace() || "|:-".contains(c));
            let cabecera = if con_cabecera { filas.drain(..2).next().unwrap() } else { Vec::new() };
            hechos.push(Bloque::Tabla { cabecera, filas });
            i = hasta;
        } else if let Some((_, primero, _)) = elemento(linea) {
            let mut elementos: Vec<Elemento> = Vec::new();
            while i < lineas.len() {
                if let Some((sangria, escrito, contenido)) = elemento(lineas[i]) {
                    let (nivel, numero) = colocar(&mut abiertos, sangria, escrito);
                    elementos.push(Elemento { nivel, numero, texto: contenido.into() });
                } else if lineas[i].starts_with(char::is_whitespace) && !lineas[i].trim().is_empty() {
                    let ultimo = elementos.last_mut().unwrap();
                    ultimo.texto.push(' ');
                    ultimo.texto += lineas[i].trim();
                } else {
                    break;
                }
                i += 1;
            }
            hechos.push(Bloque::Lista(primero.is_some(), elementos));
        } else {
            if !linea.trim().is_empty() {
                parrafo.push(linea.trim());
            }
            i += 1;
        }
    }
    if !parrafo.is_empty() {
        hechos.push(Bloque::Parrafo(parrafo.join(" ")));
    }
    hechos
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Clase {
    Encargo,
    Herramienta,
    Error,
    Texto,
}

/// Un apunte del registro de un agente. `nombre`: el del encargo o el de la herramienta.
#[derive(Debug, Clone, PartialEq)]
pub struct Apunte {
    pub clase: Clase,
    pub hora: String,
    pub nombre: String,
    pub texto: String,
}

/// «[10:42:07] resto»: la hora y lo que sigue.
fn con_hora(linea: &str) -> Option<(&str, &str)> {
    let (hora, resto) = linea.strip_prefix('[')?.split_once("] ")?;
    let bien = hora.len() == 8 && hora.bytes().enumerate().all(|(i, c)| if i % 3 == 2 { c == b':' } else { c.is_ascii_digit() });
    bien.then_some((hora, resto))
}

/// El registro de un agente, apunte a apunte. Las líneas sin hora siguen al de antes. `encargos`: cómo empieza un encargo
/// en cada idioma («Encargo:»).
pub fn apuntes(texto: &str, encargos: &[String]) -> Vec<Apunte> {
    let lineas: Vec<&str> = texto.trim_end_matches('\n').split('\n').collect();
    let con_horas = lineas.iter().any(|linea| con_hora(linea).is_some());
    let mut hechos: Vec<Apunte> = Vec::new();
    for linea in lineas {
        let (hora, resto) = con_hora(linea).unwrap_or(("", linea));
        if let Some(ultimo) = hechos.last_mut().filter(|_| con_horas && hora.is_empty()) {
            ultimo.texto.push('\n');
            ultimo.texto += linea;
            continue;
        }
        let encargo = encargos.iter().find_map(|marca| Some((marca, resto.strip_prefix(marca.as_str())?.strip_prefix(' ')?)));
        let herramienta = resto.strip_prefix("▸ ").and_then(|suyo| suyo.split_once(':')).filter(|(nombre, _)| !nombre.is_empty());
        let (clase, nombre, texto) = match (encargo, herramienta, resto.strip_prefix("✗ ")) {
            (Some((marca, texto)), ..) => (Clase::Encargo, marca.trim_end_matches(':'), texto),
            (_, Some((nombre, texto)), _) => (Clase::Herramienta, nombre, texto.strip_prefix(' ').unwrap_or(texto)),
            (.., Some(texto)) => (Clase::Error, "", texto),
            _ => (Clase::Texto, "", resto),
        };
        hechos.push(Apunte { clase, hora: hora.into(), nombre: nombre.into(), texto: texto.into() });
    }
    hechos
}

/// Un elemento de un informe: lo medido es «**Rótulo:** valor»; lo que afirma el agente, «**1.** ✓ texto», con la marca de
/// su prueba.
#[derive(Debug, PartialEq)]
pub enum DeInforme<'a> {
    Medido(&'a str, &'a str),
    Afirmado(&'a str, char, &'a str),
    Suelto(&'a str),
}

pub fn de_informe(elemento: &str) -> DeInforme<'_> {
    let Some((fuerte, resto)) = elemento.strip_prefix("**").and_then(|dentro| dentro.split_once("**")) else {
        return DeInforme::Suelto(elemento);
    };
    if fuerte.trim_end().ends_with(':') {
        return DeInforme::Medido(fuerte, resto.trim_start());
    }
    let numero = fuerte.strip_suffix('.').is_some_and(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()));
    let marca = resto.strip_prefix(' ').and_then(|resto| {
        let marca = resto.chars().next().filter(|marca| "✓✗—".contains(*marca))?;
        Some((marca, resto[marca.len_utf8()..].strip_prefix(' ')?))
    });
    match marca {
        Some((marca, texto)) if numero => DeInforme::Afirmado(fuerte, marca, texto),
        _ => DeInforme::Suelto(elemento),
    }
}

const TITULO_MINIMO: usize = 12; // «Informe: …» no deja un título que diga algo

/// Las tareas son frases largas: su título llega hasta donde empieza el detalle (dos puntos, punto y coma, punto o un
/// paréntesis que cierra la frase), sin cortar dentro de código, comillas u otro paréntesis.
pub fn separar_titulo(texto: &str) -> (String, String) {
    let c: Vec<char> = texto.chars().collect();
    let junta = |trozo: &[char]| trozo.iter().collect::<String>();
    let (mut codigo, mut negrita, mut hondo, mut parentesis) = (false, false, 0usize, 0usize);
    let mut i = 0;
    while i < c.len() {
        if c[i] == '`' {
            codigo = !codigo;
        }
        if codigo || c[i] == '`' {
            i += 1;
            continue;
        }
        if c[i] == '*' && c.get(i + 1) == Some(&'*') {
            negrita = !negrita;
            i += 2;
            continue;
        }
        let suelto = hondo == 0 && !negrita && i >= TITULO_MINIMO;
        if "(«[".contains(c[i]) {
            if hondo == 0 {
                parentesis = if c[i] == '(' && suelto && c[i - 1] == ' ' { i } else { 0 };
            }
            hondo += 1;
        } else if ")»]".contains(c[i]) {
            hondo = hondo.saturating_sub(1);
            let acaba = match c.get(i + 1) {
                None => true,
                Some(signo) => ",;:.".contains(*signo) && c.get(i + 2).is_none_or(|sigue| *sigue == ' '),
            };
            if hondo == 0 && parentesis > 0 && acaba {
                return (junta(&c[..parentesis - 1]), junta(&c[parentesis..]));
            }
        }
        if suelto && c.get(i + 1) == Some(&' ') {
            let detalle = match c[i] {
                ':' | ';' => c.get(i + 2).is_some_and(|sigue| !sigue.is_whitespace()),
                '.' => c.get(i + 2).is_some_and(|sigue| sigue.is_uppercase()),
                _ => false,
            };
            if detalle {
                return (junta(&c[..i]), junta(&c[i + 2..]));
            }
        }
        i += 1;
    }
    (texto.into(), String::new())
}

#[cfg(test)]
mod pruebas {
    use super::*;

    fn uno(nivel: usize, numero: Option<u32>, texto: &str) -> Elemento {
        Elemento { nivel, numero, texto: texto.into() }
    }

    /// Las listas de un texto como «nivel número texto», igual que en `tests/test_pagina.py`.
    fn listas(texto: &str) -> Vec<String> {
        let numero = |n: Option<u32>| n.map_or("-".into(), |n| format!("{n}."));
        let una = |e: Elemento| format!("{} {} {}", e.nivel, numero(e.numero), e.texto);
        bloques(texto)
            .into_iter()
            .flat_map(|bloque| match bloque {
                Bloque::Lista(_, elementos) => elementos.into_iter().map(una).collect(),
                _ => Vec::new(),
            })
            .collect()
    }

    #[test]
    fn el_nivel_de_una_lista_no_depende_de_como_se_sangre() {
        for sangria in ["  ", "    ", "\t"] {
            let texto = "- a\n>- b\n>>- c\n>>>- d\n>- [ ] e\n>  sigue\n- [x] f".replace('>', sangria);
            assert_eq!(listas(&texto), ["0 - a", "1 - b", "2 - c", "3 - d", "1 - [ ] e sigue", "0 - [x] f"], "{sangria:?}");
        }
        // Lo que sigue a un texto sin sangría empieza de nuevo; tras una línea en blanco, no.
        assert_eq!(listas("- a\n\n  - b\n\n    texto\n\n  - c\n\nFin\n\n  - d"), ["0 - a", "1 - b", "1 - c", "0 - d"]);
        assert_eq!(listas(&(0..8).map(|n| format!("{}- x\n", "  ".repeat(n))).collect::<String>())[7], "5 - x");
    }

    #[test]
    fn cada_lista_anidada_lleva_su_cuenta() {
        let texto = "1. a\n   - b\n   - c\n2. d\n   1. e\n   2. f\n\n3. g\n- h\n  7. i\n  7. j";
        assert_eq!(
            listas(texto),
            ["0 1. a", "1 - b", "1 - c", "0 2. d", "1 1. e", "1 2. f", "0 3. g", "0 - h", "1 7. i", "1 8. j"]
        );
        assert_eq!(listas("99999999999. a\n1. b").len(), 2);
    }

    fn llano(texto: &str) -> String {
        gtk::pango::parse_markup(&en_linea(texto), '\0').unwrap().1.to_string()
    }

    #[test]
    fn el_registro_de_un_agente_se_parte_en_apuntes() {
        let texto = "[10:00:01] Encargo: haz\n  esto\n[10:00:02] Miro.\n[10:00:03] ▸ Bash: ls: a\n[10:00:04] ✗ falla\n\n";
        let uno = |clase, hora: &str, nombre: &str, texto: &str| Apunte {
            clase,
            hora: hora.into(),
            nombre: nombre.into(),
            texto: texto.into(),
        };
        let esperados = [
            uno(Clase::Encargo, "10:00:01", "Encargo", "haz\n  esto"),
            uno(Clase::Texto, "10:00:02", "", "Miro."),
            uno(Clase::Herramienta, "10:00:03", "Bash", "ls: a"),
            uno(Clase::Error, "10:00:04", "", "falla"),
        ];
        assert_eq!(apuntes(texto, &["Task:".into(), "Encargo:".into()]), esperados);
        // Sin horas en ninguna, cada línea es un apunte.
        assert_eq!(apuntes("uno\n[no es hora] dos", &[]).len(), 2);
    }

    #[test]
    fn de_un_informe_se_distingue_lo_medido_de_lo_afirmado() {
        assert_eq!(de_informe("**Duración:** 3 min"), DeInforme::Medido("Duración:", "3 min"));
        assert_eq!(de_informe("**12.** ✗ No pasa"), DeInforme::Afirmado("12.", '✗', "No pasa"));
        for suelto in ["**1.** sin marca", "**Ojo** ✓ no es una afirmación", "sin negrita", "**sin cerrar"] {
            assert_eq!(de_informe(suelto), DeInforme::Suelto(suelto));
        }
    }

    #[test]
    fn lo_que_viene_de_las_notas_no_es_marcado() {
        for texto in ["<b>no</b> & «sí»", "`a<b` y **x & y**", "[[x<y|<i>]]"] {
            assert!(!llano(texto).is_empty(), "{texto}");
        }
        assert_eq!(llano("<b>no</b> & «sí»"), "<b>no</b> & «sí»");
        assert_eq!(en_linea("**x** y *z*"), "<b>x</b> y <i>z</i>");
    }

    #[test]
    fn de_un_enlace_queda_su_texto_y_lo_que_no_cierra_se_deja() {
        assert_eq!(llano("[[Proyectos/Faro/Ficha]] [[a|El faro]] [ver](x.md)"), "Ficha El faro ver");
        assert_eq!(llano("[ ] suelto, 2 * 3 * 4 y `sin cerrar"), "[ ] suelto, 2 * 3 * 4 y `sin cerrar");
    }

    #[test]
    fn los_bloques_de_una_ficha() {
        let texto =
            "# Uno\n\nDos\ntres\n- a\n  sigue\n  - b\n1. c\n\n| x | y |\n|---|---|\n| 1 | 2 |\n```bash\n# no es título\n```";
        assert_eq!(
            bloques(texto),
            [
                Bloque::Titulo(1, "Uno".into()),
                Bloque::Parrafo("Dos tres".into()),
                Bloque::Lista(false, vec![uno(0, None, "a sigue"), uno(1, None, "b"), uno(0, Some(1), "c")]),
                Bloque::Tabla { cabecera: vec!["x".into(), "y".into()], filas: vec![vec!["1".into(), "2".into()]] },
                Bloque::Codigo("# no es título".into()),
            ]
        );
        assert_eq!(bloques("```\nsin cerrar"), [Bloque::Codigo("sin cerrar".into())]);
    }

    #[test]
    fn nombrar_un_comentario_no_esconde_nada() {
        let texto = "Usa `<!--` aquí\n\n## Dos\n\ny `-->` allí";
        let parrafo = |texto: &str| Bloque::Parrafo(texto.into());
        assert_eq!(bloques(texto), [parrafo("Usa `<!--` aquí"), Bloque::Titulo(2, "Dos".into()), parrafo("y `-->` allí")]);
    }

    #[test]
    fn una_entrada_de_la_bitacora_es_una_lista_o_no_lo_es() {
        let par = |texto: &str, debajo: &str| (texto.to_string(), debajo.to_string());
        assert_eq!(
            elementos_de_lista("- Hecho: x\n  y\n- Pendiente: z"),
            Some(vec![par("Hecho: x y", ""), par("Pendiente: z", "")])
        );
        // Sus sublistas van aparte, con lo que las sigue.
        assert_eq!(
            elementos_de_lista("- Hecho:\n\t- a\n\t  sigue\n\n\t\t1. b\n - Pendiente: z"),
            Some(vec![par("Hecho:", "\t- a\n\t  sigue\n\t\t1. b\n"), par("Pendiente: z", "")])
        );
        assert_eq!(elementos_de_lista("- a\nsuelto"), None);
        assert_eq!(elementos_de_lista(""), None);
    }

    #[test]
    fn el_titulo_de_una_tarea_acaba_donde_empieza_el_detalle() {
        let parte = |texto: &str| {
            let (titulo, detalle) = separar_titulo(texto);
            format!("{titulo}|{detalle}")
        };
        assert_eq!(
            parte("Decidir si pasa a escritorio: lo prueba unos días"),
            "Decidir si pasa a escritorio|lo prueba unos días"
        );
        assert_eq!(parte("Informe: esto no corta"), "Informe: esto no corta|");
        assert_eq!(parte("Restaurar `a: b` en la papelera (son dos)."), "Restaurar `a: b` en la papelera|(son dos).");
        assert_eq!(parte("Probar la versión 1.2 de todo. Después, nada"), "Probar la versión 1.2 de todo|Después, nada");
        assert_eq!(parte("Mirar «esto: aquello» y (esto) también"), "Mirar «esto: aquello» y (esto) también|");
    }
}
