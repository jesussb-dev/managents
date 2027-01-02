//! Los agentes de un proyecto: las sesiones en segundo plano que ManAgents lanza sobre una tarea `#auto`, cada una en su
//! worktree y con un tope de tiempo, y las que la persona haya dejado así en esa carpeta.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::{Rc, Weak};
use std::time::Duration;

use gtk::prelude::*;

use crate::cabecera::nombre_de_herramienta;
use crate::datos::{Agente, FalloDeAgentes, Fusion, Modelo, Servicio, Tarea};
use crate::fusion::como_va;
use crate::idioma::{t, t_con};
use crate::piezas::{
    bajado, boton, boton_con, boton_de_icono, columna, dar_el_teclado, etiqueta, fila, icono, luz, muelle, parrafo, trazos,
    vaciar, Renglones, CORAL, ORO, VERDE, VIOLETA,
};
use crate::registro::De;
use crate::tiempo::cuando;
use crate::ventana::{Accion, Acciones};

/// Lo que se espera a que se confirme un borrado o se elija un modelo antes de quitar la pregunta.
pub const SIN_CONTESTAR: Duration = Duration::from_secs(30);
const A_LA_VISTA: usize = 3;
/// Con estos fallos seguidos ya no es uno suelto: se dice, si aún no se sabe qué agentes hay se pregunta menos, y se deja de
/// esperar a ver uno recién lanzado (el servidor no lanza otro en su tarea).
const FALLOS_SEGUIDOS: u32 = 3;

#[derive(Debug, Default)]
pub struct Lanzadores(RefCell<Vec<Weak<Lanzador>>>);

/// Quien no contesta al preguntarle por sus agentes.
#[derive(Debug, Clone, PartialEq)]
pub struct SinContestar {
    /// `None`: no contesta ninguna.
    herramienta: Option<String>,
    motivo: String,
    /// Las que lleva seguidas.
    veces: u32,
    /// Contestó antes, y en la lista siguen los suyos de entonces.
    sabido: bool,
}

/// Lo que el proyecto tiene en marcha, tal como se supo la última vez.
#[derive(Debug, Default)]
pub struct Marcha {
    /// `None`: aún no se sabe.
    pub servicios: Option<Vec<Servicio>>,
    /// Las consultas de servicios que han fallado seguidas y el motivo de la última.
    pub servicios_sin_contestar: Option<(u32, String)>,
    pub agentes: Option<Vec<Agente>>,
    pub sin_contestar: Vec<SinContestar>,
    pub tope: Option<u32>,
    pub modelos: Vec<Modelo>,
    /// A lo que se le ha mandado algo que aún no ha contestado («Faro/servicio/web»).
    pub ocupados: HashSet<String>,
    /// Las tareas con un agente lanzado que aún no se ha podido ver en la lista, y las consultas que han fallado desde entonces.
    pub sin_ver: HashMap<String, u32>,
    /// Se ven también los agentes más antiguos.
    pub anteriores: bool,
    /// El que se ha pedido borrar y espera el sí.
    pub borrando: Option<String>,
    /// Los botones de lanzar que hay a la vista, para que se repasen cuando cambia lo de arriba.
    pub lanzadores: Lanzadores,
}

impl Marcha {
    /// Lo de antes era de otro proyecto. Con qué se lanza es lo mismo en todos, y lo lanzado sin ver sigue lanzado.
    pub fn olvidar(&mut self) {
        (self.servicios, self.agentes, self.anteriores, self.borrando) = (None, None, false, None);
        self.sin_contestar.clear();
        self.servicios_sin_contestar = None;
    }

    /// Pone los servicios recién leídos y dice si cambia lo que se ve.
    pub fn poner_servicios(&mut self, mut servicios: Vec<Servicio>) -> bool {
        let se_decia = self.sin_noticias_de_servicios().is_some();
        self.servicios_sin_contestar = None;
        // El que docker o systemd dejan sin contestar una vez sigue como estaba: al borde del tope, cada consulta diría una
        // cosa.
        for servicio in servicios.iter_mut().filter(|servicio| servicio.sin_contestar) {
            let previo = self.servicios.iter().flatten().find(|uno| uno.id == servicio.id && !uno.sin_contestar);
            if let Some(previo) = previo.filter(|previo| previo.tropiezos + 1 < FALLOS_SEGUIDOS) {
                *servicio = Servicio { tropiezos: previo.tropiezos + 1, ..previo.clone() };
            }
        }
        let cambia = se_decia || self.servicios.as_ref() != Some(&servicios);
        self.servicios = Some(servicios);
        cambia
    }

    /// Ha fallado la consulta de servicios: se queda lo que se sabía. Dice si cambia lo que se ve.
    pub fn sin_servicios(&mut self, motivo: String) -> bool {
        let se_decia = self.sin_noticias_de_servicios();
        otro_fallo(&mut self.servicios_sin_contestar, motivo);
        self.sin_noticias_de_servicios() != se_decia
    }

    /// Por qué no se sabe cómo van los servicios, si hay que decirlo: como con los agentes, enseguida si nunca se ha sabido, o
    /// cuando el fallo dura.
    pub fn sin_noticias_de_servicios(&self) -> Option<String> {
        sin_noticias_de(&self.servicios_sin_contestar, self.servicios.as_ref().map(|servicios| !servicios.is_empty()))
    }

    /// Pone lo que han contestado las herramientas; de las que fallan se queda lo que se sabía. Devuelve lo que había y si
    /// alguna de la que no se sabía nada ha contestado ya.
    pub fn poner_agentes(&mut self, mut agentes: Vec<Agente>, fallos: Vec<FalloDeAgentes>) -> (Option<Vec<Agente>>, bool) {
        let antes = self.agentes.take();
        let fallaban = std::mem::take(&mut self.sin_contestar);
        for FalloDeAgentes { herramienta, motivo } in fallos {
            let previa = fallaban.iter().find(|una| una.herramienta.as_ref() == Some(&herramienta));
            let sabido = antes.is_some() && previa.is_none_or(|una| una.sabido);
            let veces = previa.map_or(0, |una| una.veces) + 1;
            agentes.extend(antes.iter().flatten().filter(|agente| agente.herramienta == herramienta).cloned());
            self.sin_contestar.push(SinContestar { herramienta: Some(herramienta), motivo, veces, sabido });
        }
        agentes.sort_by(|uno, otro| otro.desde.cmp(&uno.desde));
        self.agentes = Some(agentes);
        let falla = |una: &SinContestar| self.sin_contestar.iter().any(|otra| otra.herramienta == una.herramienta);
        let estrena = fallaban.iter().any(|una| una.herramienta.is_some() && !una.sabido && !falla(una));
        (antes, estrena)
    }

    /// No ha contestado ninguna: se queda lo que se sabía.
    pub fn sin_agentes(&mut self, motivo: String) {
        let sabido = self.agentes.is_some();
        match self.sin_contestar.iter_mut().find(|una| una.herramienta.is_none()) {
            Some(una) => (una.motivo, una.veces, una.sabido) = (motivo, una.veces + 1, sabido),
            None => self.sin_contestar.push(SinContestar { herramienta: None, motivo, veces: 1, sabido }),
        }
    }

    /// Por qué no se sabe cómo van los agentes, si hay que decirlo: enseguida si nunca se ha sabido, o cuando el fallo dura.
    pub fn sin_noticias(&self) -> Option<String> {
        let por_decir = || self.sin_contestar.iter().filter(|una| !una.sabido || una.veces >= FALLOS_SEGUIDOS);
        let agentes = self.agentes.as_deref().unwrap_or_default();
        if let Some(ninguna) = por_decir().find(|una| una.herramienta.is_none()) {
            let antes = if agentes.is_empty() { String::new() } else { t("Esto es lo último que se supo.") + " " };
            return Some(antes + &ninguna.motivo);
        }
        let dichos: Vec<String> = por_decir()
            .filter_map(|una| {
                let suya = una.herramienta.as_deref()?;
                let nombre = nombre_de_herramienta(suya);
                let dicho = t_con(
                    "No se pudo preguntar a {herramienta} por sus agentes: {motivo}",
                    &[("herramienta", &nombre), ("motivo", &una.motivo)],
                );
                let quedan = agentes.iter().any(|agente| agente.herramienta == suya);
                let antes = t_con("De {herramienta} se ve lo último que se supo.", &[("herramienta", &nombre)]);
                Some(if quedan { format!("{antes} {dicho}") } else { dicho })
            })
            .collect();
        (!dichos.is_empty()).then(|| dichos.join(" "))
    }

    /// Falta saber qué agentes hay, al menos los de una herramienta.
    pub fn por_saber(&self) -> bool {
        self.agentes.is_none() || self.sin_contestar.iter().any(|una| !una.sabido)
    }

    pub fn ocupado(&self, proyecto: &str, de: &str, id: &str) -> bool {
        self.ocupados.contains(&clave(proyecto, de, id))
    }

    /// Cambia algo de un momento a otro, y conviene preguntar más a menudo.
    pub fn con_prisa(&self) -> bool {
        let de_paso = |servicio: &Servicio| matches!(servicio.estado.as_str(), "arrancando" | "parando");
        self.servicios.iter().flatten().any(de_paso) || self.agentes.iter().flatten().any(Agente::trabaja)
    }

    /// Puede cambiar algo de sus agentes: hay uno vivo o un trabajo aprobado que se está fusionando.
    pub fn hay_que_preguntar_por_agentes(&self) -> bool {
        let insistir = self.por_saber() && self.sin_contestar.iter().all(|una| una.veces < FALLOS_SEGUIDOS);
        insistir || self.agentes.iter().flatten().any(|agente| agente.vivo || agente.fusionandose())
    }

    /// Está lanzado, pero no se sabe cómo queda la lista: hasta que se sepa, no se ofrece otro en esa tarea.
    pub fn lanzado_sin_ver(&mut self, clave: String) {
        self.sin_ver.insert(clave, 0);
    }

    pub fn falta_ver_alguno(&self, proyecto: &str) -> bool {
        self.sin_ver.keys().any(|tarea| tarea.starts_with(&clave(proyecto, "tarea", "")))
    }

    /// Ha llegado la lista entera de sus agentes, y manda ella. Dice si faltaba por ver alguno.
    pub fn contesta(&mut self, proyecto: &str) -> bool {
        let faltaba = self.falta_ver_alguno(proyecto);
        self.sin_ver.retain(|tarea, _| !tarea.starts_with(&clave(proyecto, "tarea", "")));
        faltaba
    }

    /// Ha fallado la consulta de sus agentes, o alguna herramienta: si el fallo dura, se deja de esperar a ver los recién
    /// lanzados. Dice si cambia algo.
    pub fn no_contesta(&mut self, proyecto: &str) -> bool {
        let (suyas, antes) = (clave(proyecto, "tarea", ""), self.sin_ver.len());
        self.sin_ver.retain(|tarea, fallos| {
            *fallos += u32::from(tarea.starts_with(&suyas));
            *fallos < FALLOS_SEGUIDOS
        });
        self.sin_ver.len() != antes
    }

    /// El agente de una tarea, si lo tiene.
    fn agente_de(&self, rama: Option<&str>) -> Option<&Agente> {
        let rama = rama?;
        self.agentes.iter().flatten().find(|agente| agente.auto && agente.rama_de_su_tarea.as_deref() == Some(rama))
    }

    /// Alguno puede haber dejado algo escrito en la bóveda desde `antes`: el que no había acabado y ya sí o, la primera vez que se
    /// pregunta, el que acabó sin nadie mirando y tiene su tarea sin informe.
    pub fn hay_que_releer(&self, antes: Option<&[Agente]>, tareas: &[Tarea]) -> bool {
        let ahora = self.agentes.as_deref().unwrap_or_default();
        match antes {
            Some(antes) => antes.iter().any(|a| {
                let Some(b) = ahora.iter().find(|b| b.id == a.id) else { return false };
                let acabo = a.sin_acabar() && b.estado != a.estado && !b.trabaja();
                // Al fusionarse se marca su tarea y se conserva su informe.
                acabo || (a.fusionandose() && b.fusion.as_ref().is_some_and(|fusion| fusion.paso == "fusionada"))
            }),
            None => {
                tareas.iter().any(|tarea| tarea.revisar && tarea.informe.is_none() && tarea.borrador.is_none())
                    && ahora.iter().any(|agente| agente.auto && !agente.trabaja())
            }
        }
    }
}

/// Ha vuelto a fallar una consulta que se repite: las veces que lleva seguidas y el motivo de la última.
pub fn otro_fallo(fallos: &mut Option<(u32, String)>, motivo: String) {
    let veces = fallos.as_ref().map_or(0, |(veces, _)| *veces) + 1;
    *fallos = Some((veces, motivo));
}

/// Lo que hay que decir de esos fallos, si hay que decirlo: enseguida si nunca se ha sabido nada (`sabido`, `None`), o cuando
/// duran. `sabido` dice si se ve algo de lo de antes.
pub fn sin_noticias_de(fallos: &Option<(u32, String)>, sabido: Option<bool>) -> Option<String> {
    let (veces, motivo) = fallos.as_ref()?;
    match sabido {
        Some(_) if *veces < FALLOS_SEGUIDOS => None,
        Some(true) => Some(t("Esto es lo último que se supo.") + " " + motivo),
        _ => Some(motivo.clone()),
    }
}

pub fn clave(proyecto: &str, de: &str, id: &str) -> String {
    format!("{proyecto}/{de}/{id}")
}

impl Agente {
    pub fn trabaja(&self) -> bool {
        self.estado == "trabajando"
    }

    fn fusionandose(&self) -> bool {
        self.fusion.as_ref().is_some_and(Fusion::en_curso)
    }

    fn sin_acabar(&self) -> bool {
        self.trabaja() || self.estado == "esperando"
    }
}

/// Cómo se llama y cómo se ve el estado de un agente: su nombre, el color de la luz, si brilla y el del texto.
pub fn aspecto(estado: &str) -> (String, &'static str, bool, &'static str) {
    match estado {
        "trabajando" => (t("Trabajando…"), VIOLETA, true, "violeta"),
        "esperando" => (t("Espera una respuesta"), CORAL, true, "coral"),
        "terminado" => (t("Ha terminado"), VERDE, true, "verde"),
        "parado" => (t("Parado sin acabar"), ORO, false, "oro"),
        _ => (t("No se sabe"), "#444b69", false, "menor"),
    }
}

/// Lo que se dice debajo de su estado, si hace falta. Del parado, por qué paró; un servidor de antes no lo manda, y entonces
/// no se dice.
fn aclaracion(agente: &Agente) -> Option<String> {
    match agente.estado.as_str() {
        "esperando" => Some(t("Adjunta la sesión para contestarle.")),
        "parado" => {
            let por_que = match agente.paro.as_deref() {
                Some("tope") => Some(t("La paró el tope de tiempo.")),
                Some("panel") => Some(t("La pararon desde el panel.")),
                Some("fallo") => Some(t("Se paró sola por un fallo.")),
                Some("nadie" | "no consta") => Some(t("No consta por qué se paró.")),
                _ => None,
            };
            let donde = if agente.auto {
                t("Cómo acabó y lo que hizo están en su informe.")
            } else {
                t("Lo que dejó dicho está en el registro.")
            };
            Some(por_que.into_iter().chain([donde]).collect::<Vec<_>>().join(" "))
        }
        _ => None,
    }
}

/// Los que se ven: los más recientes y los que siguen vivos o, si se pide, todos.
fn a_la_vista(agentes: &[Agente], todos: bool) -> Vec<&Agente> {
    agentes.iter().enumerate().filter(|(i, agente)| todos || *i < A_LA_VISTA || agente.vivo).map(|(_, agente)| agente).collect()
}

/// El bloque entero, si hay alguno o no se puede saber.
pub fn bloque(proyecto: &str, marcha: &Marcha, acciones: &Acciones) -> Option<gtk::Widget> {
    let (agentes, falta) = (marcha.agentes.as_deref().unwrap_or_default(), marcha.sin_noticias());
    if agentes.is_empty() && falta.is_none() {
        return None;
    }
    let trabajando = agentes.iter().filter(|agente| agente.trabaja()).count();
    let resumen = match (trabajando, agentes.len()) {
        (_, 0) => String::new(),
        (0, 1) => format!("1 {}", t("sesión")),
        (0, n) => format!("{n} {}", t("sesiones")),
        (n, _) => t_con("{n} trabajando", &[("n", &n)]),
    };
    let titulo = fila(
        8,
        &[
            icono(trazos::AGENTE, 16).upcast_ref(),
            etiqueta(&t("Agentes"), &["mediano", "negrita"]).upcast_ref(),
            muelle().upcast_ref(),
            etiqueta(&resumen, &["menor", "cifras"]).upcast_ref(),
        ],
    );
    titulo.add_css_class("secundario");
    let todo = columna(8, &[titulo.upcast_ref()]);
    if let Some(falta) = falta {
        todo.append(&parrafo(&gtk::glib::markup_escape_text(&falta), &["menor"]));
        // el motivo es de fuera
    }
    for agente in a_la_vista(agentes, marcha.anteriores) {
        todo.append(&un_agente(proyecto, agente, marcha, acciones));
    }
    let de_mas = agentes.len() - a_la_vista(agentes, false).len();
    if de_mas > 0 {
        let texto = match (marcha.anteriores, de_mas) {
            (true, _) => t("Ver solo las últimas"),
            (_, 1) => t("Ver 1 anterior"),
            (_, n) => t_con("Ver {n} anteriores", &[("n", &n)]),
        };
        let suyas = acciones.clone();
        let ver = boton_con(&etiqueta(&texto, &["enlazado"]), &["suelto"], move || suyas(Accion::VerAnteriores));
        ver.set_widget_name("agentes-anteriores");
        ver.set_halign(gtk::Align::Start);
        todo.append(&ver);
    }
    Some(todo.upcast())
}

fn un_agente(proyecto: &str, agente: &Agente, marcha: &Marcha, acciones: &Acciones) -> gtk::Widget {
    let ocupado = marcha.ocupado(proyecto, "agente", &agente.id);
    let (estado, tono, encendida, clase) = aspecto(&agente.estado);
    let nombre = [&agente.nombre, &agente.tarea].into_iter().find(|uno| !uno.is_empty()).cloned();
    let nombre = nombre.unwrap_or_else(|| t("Sin nombre"));
    let nombre = parrafo(&gtk::glib::markup_escape_text(&nombre), &["texto", "negrita"]);
    let datos = Renglones::nuevos(8, 0);
    datos.append(&etiqueta(&estado, &["chico", "negrita", clase]));
    if let Some(desde) = &agente.desde {
        datos.append(&etiqueta(&cuando(desde), &["menor"]));
    }
    if agente.herramienta != "claude-code" {
        let herramienta = nombre_de_herramienta(&agente.herramienta);
        let suya = etiqueta(herramienta, &["chico", "de-herramienta"]);
        suya.set_tooltip_text(Some(&t_con("Agente de {herramienta}", &[("herramienta", &herramienta)])));
        datos.append(&suya);
    }
    let textos = columna(2, &[nombre.upcast_ref()]);
    if !agente.nombre.is_empty() && !agente.tarea.is_empty() {
        textos.append(&parrafo(&gtk::glib::markup_escape_text(&agente.tarea), &["menor"]));
    }
    textos.append(&datos);
    textos.set_hexpand(true);
    if let Some(aclaracion) = aclaracion(agente) {
        textos.append(&parrafo(&gtk::glib::markup_escape_text(&aclaracion), &["menor"]));
    }
    if let Some(rama) = agente.rama.as_deref().filter(|rama| !rama.is_empty()) {
        let marca = bajado(3, icono(trazos::RAMA, 12));
        marca.set_valign(gtk::Align::Start);
        let rama = parrafo(&gtk::glib::markup_escape_text(rama), &["mono"]);
        rama.set_hexpand(true);
        let suya = bajado(2, fila(6, &[marca.upcast_ref(), rama.upcast_ref()]));
        suya.add_css_class("menor");
        textos.append(&suya);
    }
    let punto = bajado(6, luz(9, tono, encendida));
    punto.set_valign(gtk::Align::Start);
    let arriba = fila(9, &[punto.upcast_ref(), textos.upcast_ref()]);
    if agente.sesion.is_some() {
        let (suyas, id) = (acciones.clone(), agente.id.clone());
        let nombrar = boton_de_icono(trazos::LAPIZ, 14, &t("Ponerle nombre"), &["boton", "de-icono", "sin-marco"], move || {
            suyas(Accion::NombrarAgente(id.clone()))
        });
        nombrar.set_widget_name(&format!("nombrar-{}", agente.id));
        nombrar.set_valign(gtk::Align::Start);
        arriba.append(&nombrar);
    }
    if !agente.trabaja() {
        let (suyas, id) = (acciones.clone(), agente.id.clone());
        let clases = ["boton", "de-icono", "borra", "sin-marco"];
        let pedir = boton_de_icono(trazos::PAPELERA, 14, &t("Borrar el agente"), &clases, move || {
            suyas(Accion::PreguntarPorAgente(Some(id.clone())))
        });
        pedir.set_tooltip_text(Some(&t("Borrar el agente: su sesión, su worktree y su conversación")));
        pedir.set_widget_name(&format!("pedir-borrar-{}", agente.id));
        pedir.set_valign(gtk::Align::Start);
        pedir.set_sensitive(!ocupado);
        arriba.append(&pedir);
    }

    let hecho = columna(11, &[arriba.upcast_ref()]);
    if let Some(fusion) = &agente.fusion {
        let suya = como_va(fusion, acciones);
        let poner = |nombre: &str, texto: String, pista: Option<String>, que: &'static str| {
            let (suyas, id) = (acciones.clone(), agente.id.clone());
            let uno = boton(None, &texto, &["boton"], move || suyas(Accion::MandarAlAgente { id: id.clone(), que }));
            uno.set_tooltip_text(pista.as_deref());
            uno.set_widget_name(&format!("{nombre}-{}", agente.id));
            uno.set_halign(gtk::Align::Start);
            uno.set_sensitive(!ocupado);
            suya.append(&bajado(5, uno));
        };
        if fusion.fallida() {
            poner("reintentar", t("Volver a intentarlo"), None, "fusionar");
        } else if fusion.se_puede_dejar() {
            let pista = t("ManAgents ya no lo fusionará. Su rama y su PR, si la tiene, se quedan");
            poner("dejar", t("Dejar de fusionar"), Some(pista), "dejar");
        }
        suya.add_css_class("recuadro");
        hecho.append(&suya);
    }
    hecho.append(&botones(agente, ocupado, acciones));
    if marcha.borrando.as_ref() == Some(&agente.id) {
        hecho.append(&pregunta(agente, acciones));
    }
    hecho.add_css_class("tarjeta");
    hecho.upcast()
}

/// De dos en dos: primero la sesión (adjuntarla, su registro, pararla) y después su informe (abrirlo, conservarlo). Si
/// quedan impares, el último ocupa la fila entera.
fn botones(agente: &Agente, ocupado: bool, acciones: &Acciones) -> gtk::Grid {
    let id = &agente.id;
    let uno = |trazo, texto: String, nombre: &str, accion: Accion| {
        let suyas = acciones.clone();
        let hecho = boton(Some(trazo), &texto, &["boton"], move || suyas(accion.clone()));
        hecho.set_widget_name(&format!("{nombre}-{id}"));
        hecho
    };
    let mandar = |trazo, texto: String, que: &'static str| {
        let hecho = uno(trazo, texto, que, Accion::MandarAlAgente { id: id.clone(), que });
        hecho.set_sensitive(!ocupado);
        hecho.upcast::<gtk::Widget>()
    };
    let mut puestos: Vec<gtk::Widget> = Vec::new();
    // Uno de OpenCode no se adjunta mientras trabaja: se abre su sesión cuando acaba.
    if agente.adjuntable {
        let dentro = uno(trazos::TERMINAL, t("Adjuntar"), "adjuntar", Accion::Adjuntar(id.clone()));
        dentro.set_sensitive(!ocupado);
        dentro.set_hexpand(true);
        let (suyas, suyo) = (acciones.clone(), id.clone());
        let fuera = boton_de_icono(trazos::FUERA, 13, &t("Adjuntar en Konsole"), &["boton", "de-icono"], move || {
            suyas(Accion::MandarAlAgente { id: suyo.clone(), que: "adjuntar" })
        });
        fuera.set_widget_name(&format!("adjuntar-fuera-{id}"));
        fuera.set_sensitive(!ocupado);
        puestos.push(fila(6, &[dentro.upcast_ref(), fuera.upcast_ref()]).upcast());
    }
    let leer = |que| Accion::LeerAgente { id: id.clone(), que };
    puestos.push(uno(trazos::DOCUMENTO, t("Registro"), "registro", leer(De::Agente)).upcast());
    if agente.vivo {
        puestos.push(mandar(trazos::PARAR, t("Parar"), "parar"));
    }
    if agente.auto {
        let informe = uno(trazos::HECHO, t("Informe"), "informe", leer(De::Informe));
        informe.set_tooltip_text(Some(&t(
            "Lo que mide ManAgents de su trabajo y lo que afirma el agente, con la marca de su prueba",
        )));
        puestos.push(informe.upcast());
    }
    if agente.auto && !agente.trabaja() {
        let (ultimo, dicho) = if agente.conservado {
            let dentro = fila(6, &[icono(trazos::HECHO, 13).upcast_ref(), etiqueta(&t("Conservado"), &[]).upcast_ref()]);
            dentro.set_halign(gtk::Align::Center);
            dentro.set_hexpand(true);
            let hecho = fila(0, &[dentro.upcast_ref()]);
            hecho.add_css_class("conservado");
            (hecho.upcast(), t("Su informe y su registro están en Informes/ del proyecto: se abren en «Informes guardados»"))
        } else {
            let hecho = mandar(trazos::HECHO, t("Conservar"), "conservar");
            hecho.add_css_class("abierta");
            (hecho, t("Lo das por bueno: su informe y su registro de ahora pasan a Informes/ del proyecto y ya no cambian"))
        };
        ultimo.set_tooltip_text(Some(&dicho));
        puestos.push(ultimo);
    }
    let rejilla = gtk::Grid::builder().column_homogeneous(true).column_spacing(8).row_spacing(8).build();
    let cuantos = puestos.len();
    for (i, puesto) in puestos.iter().enumerate() {
        let sola = i + 1 == cuantos && cuantos % 2 == 1;
        rejilla.attach(puesto, i as i32 % 2, i as i32 / 2, if sola { 2 } else { 1 }, 1);
    }
    rejilla
}

fn pregunta(agente: &Agente, acciones: &Acciones) -> gtk::Widget {
    let mut dicho = vec![if agente.auto {
        t("¿Borrar el agente? Se borran su sesión, su worktree y su conversación.")
    } else {
        t("¿Borrar esta sesión en segundo plano? Se borran la sesión, su worktree y su conversación.")
    }];
    if agente.auto {
        dicho.push(if agente.conservado {
            t("Su informe y su registro siguen en Informes/.")
        } else {
            t("Su informe y su registro no están conservados: se perderán.")
        });
    }
    if agente.vivo {
        dicho.push(t("Antes se para."));
    }
    dicho.push(t("Si su rama tiene commits que no están en otra rama, no se borra."));
    let texto = parrafo(&gtk::glib::markup_escape_text(&dicho.join(" ")), &["chico", "secundario"]);
    let (suyas, id) = (acciones.clone(), agente.id.clone());
    let borrar = boton(Some(trazos::PAPELERA), &t("Borrar"), &["boton", "de-peligro"], move || {
        suyas(Accion::MandarAlAgente { id: id.clone(), que: "borrar" })
    });
    borrar.set_widget_name(&format!("borrar-{}", agente.id));
    let suyas = acciones.clone();
    let cancelar =
        boton_con(&etiqueta(&t("Cancelar"), &["enlazado"]), &["suelto"], move || suyas(Accion::PreguntarPorAgente(None)));
    cancelar.set_widget_name(&format!("no-borrar-{}", agente.id));
    let hecha = columna(8, &[texto.upcast_ref(), fila(9, &[borrar.upcast_ref(), cancelar.upcast_ref()]).upcast_ref()]);
    hecha.add_css_class("recuadro");
    hecha.add_css_class("de-coral");
    hecha.upcast()
}

/// El botón de una tarea `#auto`. Lanzar un agente gasta tokens y trabaja solo: pulsarlo no lanza, abre la elección de
/// modelo, y es elegir uno lo que lo lanza. Con un agente en su tarea no hay botón, sino cómo va: solo se lanza otro cuando
/// ese se borra.
pub fn boton_de_lanzar(proyecto: &str, tarea: &Tarea, marcha: &Rc<RefCell<Marcha>>, acciones: &Acciones) -> gtk::Widget {
    let caja = columna(6, &[]);
    caja.set_halign(gtk::Align::Start);
    let suyo = Rc::new(Lanzador {
        caja: caja.downgrade(),
        nombre: format!("agente-{}", tarea.linea),
        clave: clave(proyecto, "tarea", &tarea.texto),
        rama: tarea.rama.clone(),
        linea: tarea.linea,
        texto: tarea.texto.clone(),
        marcha: marcha.clone(),
        acciones: acciones.clone(),
        veces: Cell::new(0),
        eligiendo: Cell::new(false),
    });
    suyo.reposo();
    {
        let marcha = marcha.borrow();
        let mut puestos = marcha.lanzadores.0.borrow_mut();
        puestos.retain(|uno| uno.strong_count() > 0); // los de antes de repintar
        puestos.push(Rc::downgrade(&suyo));
    }
    // La caja es la dueña: se va con ella.
    let dueno = RefCell::new(Some(suyo));
    caja.connect_destroy(move |_| drop(dueno.take()));
    caja.upcast()
}

/// Ha cambiado lo que hay en marcha: cada botón se pone al día, sin cerrar la elección que esté abierta en otro.
pub fn repasar(marcha: &Rc<RefCell<Marcha>>) {
    let vivos: Vec<Rc<Lanzador>> = marcha.borrow().lanzadores.0.borrow().iter().filter_map(Weak::upgrade).collect();
    for uno in vivos {
        uno.repasar();
    }
}

#[derive(Debug, PartialEq)]
enum Puede {
    Lanzar,
    /// Aún no se sabe si ya tiene uno, y no se ofrece.
    NoSeSabe,
    Lanzando,
    /// Ya tiene uno, en este estado.
    Tiene(String),
}

fn puede(marcha: &Marcha, clave: &str, rama: Option<&str>) -> Puede {
    if marcha.ocupados.contains(clave) {
        Puede::Lanzando
    } else if let Some(suyo) = marcha.agente_de(rama) {
        Puede::Tiene(suyo.estado.clone())
    } else if marcha.por_saber() || marcha.sin_ver.contains_key(clave) {
        Puede::NoSeSabe
    } else {
        Puede::Lanzar
    }
}

struct Lanzador {
    /// Es su dueña: con una referencia de las que cuentan, ninguno de los dos se iría nunca.
    caja: gtk::glib::WeakRef<gtk::Box>,
    nombre: String,
    clave: String,
    rama: Option<String>,
    linea: u32,
    texto: String,
    marcha: Rc<RefCell<Marcha>>,
    acciones: Acciones,
    /// Cuántas veces se ha abierto la elección: cada una caduca por su lado.
    veces: Cell<u32>,
    eligiendo: Cell<bool>,
}

impl Lanzador {
    fn puede(&self) -> Puede {
        puede(&self.marcha.borrow(), &self.clave, self.rama.as_deref())
    }

    /// Con la elección abierta solo se cierra si ya no se puede lanzar.
    fn repasar(self: &Rc<Self>) {
        if !self.eligiendo.get() || self.puede() != Puede::Lanzar {
            self.volver();
        }
    }

    fn reposo(self: &Rc<Self>) {
        let Some(caja) = self.caja.upgrade() else { return };
        self.veces.set(self.veces.get() + 1);
        self.eligiendo.set(false);
        vaciar(&caja);
        let puede = self.puede();
        if let Puede::Tiene(estado) = &puede {
            let (nombre, tono, encendida, clase) = aspecto(estado);
            let punto = luz(8, tono, encendida);
            punto.set_valign(gtk::Align::Center);
            let dicho = etiqueta(&nombre, &["chico", "negrita", clase]);
            dicho.set_widget_name(&self.nombre);
            caja.append(&fila(7, &[punto.upcast_ref(), dicho.upcast_ref()]));
            if !matches!(estado.as_str(), "trabajando" | "esperando") {
                caja.append(&parrafo(&t("Para lanzar otro, borra antes este agente."), &["menor"]));
            }
            return;
        }
        let texto = if puede == Puede::Lanzando { t("Lanzando…") } else { t("Lanzar agente") };
        let suyo = Rc::downgrade(self);
        let lanzar = boton(Some(trazos::AGENTE), &texto, &["boton", "lanzar"], move || {
            if let Some(suyo) = suyo.upgrade().filter(|suyo| suyo.puede() == Puede::Lanzar) {
                suyo.elegir();
            }
        });
        let falta = self.marcha.borrow().sin_noticias().filter(|_| puede == Puede::NoSeSabe);
        let abre = || t("Abre un agente en segundo plano, en su propio worktree, para esta tarea");
        lanzar.set_tooltip_text(Some(&falta.unwrap_or_else(abre)));
        lanzar.set_widget_name(&self.nombre);
        lanzar.set_halign(gtk::Align::Start);
        lanzar.set_sensitive(puede == Puede::Lanzar);
        caja.append(&lanzar);
    }

    fn volver(self: &Rc<Self>) {
        let Some(caja) = self.caja.upgrade() else { return };
        let con_el_teclado = caja.root().and_then(|raiz| raiz.focus()).is_some_and(|foco| foco.is_ancestor(&caja));
        self.reposo();
        if con_el_teclado {
            dar_el_teclado(&caja, &self.nombre);
        }
    }

    fn elegir(self: &Rc<Self>) {
        let Some(caja) = self.caja.upgrade() else { return };
        self.eligiendo.set(true);
        vaciar(&caja);
        let marcha = self.marcha.borrow();
        let modelos = if marcha.modelos.is_empty() {
            let nota = String::new();
            vec![Modelo { id: None, nombre: t("Lanzar"), nota, defecto: true, herramienta: "claude-code".into() }]
        } else {
            marcha.modelos.clone()
        };
        let varias = modelos.iter().any(|modelo| modelo.herramienta != modelos[0].herramienta);
        let pregunta = if varias { t("¿Con qué herramienta y modelo?") } else { t("¿Con qué modelo?") };
        let cuanto = match marcha.tope {
            Some(tope) => t_con("Trabajará solo hasta {tope} min.", &[("tope", &tope)]),
            None => t("Trabajará solo."),
        };
        caja.append(&parrafo(&format!("{cuanto} {pregunta}"), &["chico", "secundario"]));
        let opciones = Renglones::nuevos(6, 6);
        for modelo in &modelos {
            let dentro = fila(6, &[]);
            // Los de otra herramienta llevan su nombre delante: «OpenCode · su modelo».
            if modelo.herramienta != "claude-code" {
                let suya = format!("{} ·", nombre_de_herramienta(&modelo.herramienta));
                dentro.append(&etiqueta(&suya, &["negrita", "violeta"]));
            }
            dentro.append(&etiqueta(&modelo.nombre, &[]));
            if modelo.defecto && modelos.len() > 1 {
                dentro.append(&etiqueta(&t("por defecto"), &["apagado"]));
            }
            let (suyo, este) = (Rc::downgrade(self), modelo.clone());
            let elegir = boton_con(&dentro, &["boton"], move || {
                let Some(suyo) = suyo.upgrade() else { return };
                suyo.volver();
                (suyo.acciones)(Accion::Lanzar { linea: suyo.linea, texto: suyo.texto.clone(), modelo: este.clone() });
            });
            if modelo.defecto {
                elegir.add_css_class("por-defecto");
                elegir.set_widget_name("por-defecto");
            }
            elegir.set_tooltip_text(Some(modelo.nota.as_str()).filter(|nota| !nota.is_empty()));
            opciones.append(&elegir);
        }
        caja.append(&opciones);
        let suyo = Rc::downgrade(self);
        let cancelar = boton_con(&etiqueta(&t("Cancelar"), &["enlazado"]), &["suelto"], move || {
            if let Some(suyo) = suyo.upgrade() {
                suyo.volver();
            }
        });
        cancelar.set_widget_name("sin-lanzar");
        cancelar.set_halign(gtk::Align::Start);
        caja.append(&cancelar);
        // Sin ninguno por defecto, el teclado no va a un modelo: un Intro de más lo lanzaría.
        if !dar_el_teclado(&caja, "por-defecto") {
            dar_el_teclado(&caja, "sin-lanzar");
        }
        // Si se deja abierto, se cierra solo: que no quede armado para un clic despistado.
        let vez = self.veces.get() + 1;
        self.veces.set(vez);
        let suyo = Rc::downgrade(self);
        gtk::glib::timeout_add_local_once(SIN_CONTESTAR, move || {
            if let Some(suyo) = suyo.upgrade().filter(|suyo| suyo.veces.get() == vez) {
                suyo.volver();
            }
        });
    }
}

#[cfg(test)]
mod pruebas {
    use super::*;

    fn uno(id: &str, estado: &str, vivo: bool) -> Agente {
        Agente {
            id: id.into(),
            tarea: "x".into(),
            nombre: String::new(),
            sesion: None,
            auto: true,
            estado: estado.into(),
            vivo,
            desde: None,
            rama: None,
            rama_de_su_tarea: None,
            paro: None,
            herramienta: "claude-code".into(),
            adjuntable: true,
            conservado: false,
            fusion: None,
        }
    }

    fn fusion(paso: &str) -> Option<Fusion> {
        let de = |paso: &str| Fusion {
            paso: paso.into(),
            commit: "1a".into(),
            pr: None,
            motivo: None,
            aviso: None,
            esperando: vec![],
            dejando: false,
        };
        Some(de(paso))
    }

    #[test]
    fn al_fusionarse_se_relee_el_proyecto_y_mientras_tanto_se_sigue_preguntando() {
        let con = |paso: &str| Agente { fusion: fusion(paso), ..uno("a", "terminado", false) };
        let marcha = |agente| Marcha { agentes: Some(vec![agente]), ..Marcha::default() };
        for (antes, ahora, releer) in
            [("pruebas", "fusionada", true), ("pruebas", "fallida", false), ("fusionada", "fusionada", false)]
        {
            assert_eq!(marcha(con(ahora)).hay_que_releer(Some(&[con(antes)]), &[]), releer, "{antes} → {ahora}");
        }
        assert!(marcha(con("pruebas")).hay_que_preguntar_por_agentes());
        assert!(!marcha(con("fusionada")).hay_que_preguntar_por_agentes());
    }

    fn de(herramienta: &str, id: &str, desde: &str) -> Agente {
        Agente { herramienta: herramienta.into(), desde: Some(desde.into()), ..uno(id, "trabajando", false) }
    }

    fn falla(herramienta: &str) -> Vec<FalloDeAgentes> {
        vec![FalloDeAgentes { herramienta: herramienta.into(), motivo: "no contesta".into() }]
    }

    fn ids(marcha: &Marcha) -> String {
        marcha.agentes.iter().flatten().map(|agente| agente.id.as_str()).collect()
    }

    fn servicio(estado: &str) -> Servicio {
        let sin_contestar = estado == "sin contestar";
        serde_json::from_value(serde_json::json!({
            "id": "web", "tipo": "proceso", "nombre": "Web", "puerto": null, "contenedores": [], "detalle": "",
            "estado": if sin_contestar { "desconocido" } else { estado }, "sin_contestar": sin_contestar,
        }))
        .unwrap()
    }

    fn estados(marcha: &Marcha) -> String {
        marcha.servicios.iter().flatten().map(|servicio| servicio.estado.as_str()).collect()
    }

    #[test]
    fn si_nunca_se_ha_sabido_de_los_servicios_el_motivo_se_dice_al_primer_fallo() {
        let mut marcha = Marcha::default();
        assert_eq!(marcha.sin_noticias_de_servicios(), None, "aún no se ha preguntado");
        assert!(marcha.sin_servicios("no responde".into()), "hay que pintarlo");
        assert_eq!(marcha.sin_noticias_de_servicios().as_deref(), Some("no responde"));
        assert!(!marcha.sin_servicios("no responde".into()), "ya se dice");
        assert!(marcha.sin_servicios("otra cosa".into()), "el motivo es otro");
        assert!(marcha.poner_servicios(vec![servicio("parado")]));
        assert_eq!(marcha.sin_noticias_de_servicios(), None);
    }

    #[test]
    fn con_los_servicios_sabidos_un_fallo_suelto_no_se_dice_y_el_que_dura_si() {
        let mut marcha = Marcha::default();
        marcha.poner_servicios(vec![servicio("en_marcha")]);
        for tanda in 1..=2 {
            for vez in 1..=3 {
                assert_eq!(marcha.sin_servicios("no responde".into()), vez == 3, "{tanda}, {vez}");
                assert_eq!((estados(&marcha).as_str(), marcha.sin_noticias_de_servicios().is_some()), ("en_marcha", vez == 3));
            }
            assert_eq!(marcha.sin_noticias_de_servicios().unwrap(), "Esto es lo último que se supo. no responde");
            // Contesta lo mismo que se sabía: hay que quitar el motivo, y la cuenta empieza otra vez.
            assert!(marcha.poner_servicios(vec![servicio("en_marcha")]));
            assert_eq!(marcha.sin_noticias_de_servicios(), None);
            assert!(!marcha.poner_servicios(vec![servicio("en_marcha")]), "nada cambia");
        }
        marcha.sin_servicios("no responde".into());
        marcha.olvidar();
        assert!(marcha.sin_servicios("no responde".into()), "de otro proyecto no se sabe nada");
        assert_eq!(marcha.sin_noticias_de_servicios().as_deref(), Some("no responde"));
    }

    #[test]
    fn un_servicio_sin_contestar_una_vez_sigue_como_estaba() {
        let mut marcha = Marcha::default();
        marcha.poner_servicios(vec![servicio("sin contestar")]);
        assert_eq!(estados(&marcha), "desconocido", "no se sabía nada de él");
        for _ in 1..=2 {
            marcha.poner_servicios(vec![servicio("en_marcha")]);
            for vez in 1..=4 {
                marcha.poner_servicios(vec![servicio("sin contestar")]);
                assert_eq!(estados(&marcha), if vez < 3 { "en_marcha" } else { "desconocido" }, "{vez}");
            }
        }
        // Un error de docker o de systemd no es un tropiezo.
        marcha.poner_servicios(vec![servicio("en_marcha")]);
        marcha.poner_servicios(vec![servicio("desconocido")]);
        assert_eq!(estados(&marcha), "desconocido");
    }

    #[test]
    fn si_una_herramienta_no_contesta_se_queda_lo_que_se_sabia_de_ella() {
        for (cae, sigue, nombre) in [("claude-code", "opencode", "Claude Code"), ("opencode", "claude-code", "OpenCode")] {
            let mut marcha = Marcha::default();
            marcha.poner_agentes(vec![de(cae, "a", "2026-02"), de(sigue, "b", "2026-01")], vec![]);
            for vez in 1..=3 {
                let (antes, estrena) = marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], falla(cae));
                assert_eq!((ids(&marcha).as_str(), antes == marcha.agentes, estrena), ("ab", true, false), "{cae}");
                assert_eq!((marcha.sin_noticias().is_some(), marcha.por_saber()), (vez == 3, false), "{cae}, {vez}");
            }
            let dicho = marcha.sin_noticias().unwrap();
            assert!(dicho.contains(nombre) && dicho.ends_with("no contesta"), "{dicho}");
            // Al contestar otra vez manda lo que diga: el que ya no está, no está.
            marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], vec![]);
            assert_eq!((ids(&marcha).as_str(), marcha.sin_noticias()), ("b", None));
        }
    }

    #[test]
    fn de_la_que_no_ha_contestado_nunca_se_dice_enseguida_y_no_se_ofrece_lanzar() {
        for (cae, sigue) in [("claude-code", "opencode"), ("opencode", "claude-code")] {
            let mut marcha = Marcha::default();
            let mira = |marcha: &Marcha| puede(marcha, "Faro/tarea/x", Some("worktree-auto-x"));
            for vez in 1..=3 {
                marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], falla(cae));
                assert_eq!((ids(&marcha).as_str(), mira(&marcha)), ("b", Puede::NoSeSabe), "{cae}");
                assert!(marcha.sin_noticias().is_some());
                assert_eq!(marcha.hay_que_preguntar_por_agentes(), vez < 3, "insiste, y luego pregunta menos");
            }
            let (_, estrena) = marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], vec![]);
            assert_eq!((estrena, mira(&marcha), marcha.sin_noticias()), (true, Puede::Lanzar, None));
        }
    }

    #[test]
    fn tras_lanzar_sin_verlo_una_lista_a_medias_no_vuelve_a_ofrecerlo() {
        let mira = |marcha: &Marcha| puede(marcha, "Faro/tarea/x", Some("worktree-auto-x"));
        for (cae, sigue) in [("claude-code", "opencode"), ("opencode", "claude-code")] {
            let mut marcha = Marcha::default();
            marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], vec![]);
            marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], falla(cae)); // ya fallaba, y se sabía lo suyo
            assert_eq!(mira(&marcha), Puede::Lanzar);
            marcha.agentes = None; // lanzado, y no se pudo leer cómo quedan
            marcha.poner_agentes(vec![de(sigue, "b", "2026-01")], falla(cae));
            assert_eq!(mira(&marcha), Puede::NoSeSabe, "puede ser de {cae}, que no contesta");
            let suyo = Agente { rama_de_su_tarea: Some("worktree-auto-x".into()), ..de(cae, "a", "2026-02") };
            marcha.poner_agentes(vec![suyo, de(sigue, "b", "2026-01")], vec![]);
            assert_eq!(mira(&marcha), Puede::Tiene("trabajando".into()));
        }
    }

    #[test]
    fn no_poder_preguntar_a_ninguna_no_es_que_no_haya_agentes() {
        let mut marcha = Marcha::default();
        marcha.sin_agentes("sin claude".into());
        assert_eq!((marcha.agentes.is_none(), marcha.por_saber()), (true, true));
        assert_eq!(marcha.sin_noticias().as_deref(), Some("sin claude"));
        marcha.poner_agentes(vec![de("opencode", "b", "2026-01")], vec![]);
        for vez in 1..=3 {
            marcha.sin_agentes("sin claude".into());
            assert_eq!((ids(&marcha).as_str(), marcha.sin_noticias().is_some()), ("b", vez == 3));
        }
        marcha.olvidar();
        assert_eq!(marcha.sin_noticias(), None);
    }

    #[test]
    fn del_parado_se_dice_por_que_paro_solo_si_consta() {
        let informe = "Cómo acabó y lo que hizo están en su informe.";
        for (paro, dice) in [
            (Some("tope"), "La paró el tope de tiempo. "),
            (Some("panel"), "La pararon desde el panel. "),
            (Some("fallo"), "Se paró sola por un fallo. "),
            (Some("nadie"), "No consta por qué se paró. "),
            (Some("no consta"), "No consta por qué se paró. "),
            (Some("otra cosa"), ""),
            (None, ""),
        ] {
            let parado = Agente { paro: paro.map(Into::into), ..uno("a", "parado", false) };
            assert_eq!(aclaracion(&parado), Some(format!("{dice}{informe}")));
            let suya = Agente { auto: false, ..parado };
            assert_eq!(aclaracion(&suya), Some(format!("{dice}Lo que dejó dicho está en el registro.")));
        }
        let acabado = Agente { paro: Some("tope".into()), ..uno("a", "terminado", false) };
        assert_eq!(aclaracion(&acabado), None, "lo paró el tope, pero ya había acabado");
    }

    #[test]
    fn a_la_vista_quedan_los_ultimos_y_los_que_siguen_vivos() {
        let todos: Vec<Agente> = (0..6).map(|i| uno(&i.to_string(), "terminado", i == 4)).collect();
        let vistos = |anteriores| a_la_vista(&todos, anteriores).iter().map(|a| a.id.clone()).collect::<String>();
        assert_eq!((vistos(false), vistos(true)), ("0124".into(), "012345".into()));
    }

    #[test]
    fn solo_se_ofrece_lanzar_si_la_tarea_no_tiene_agente() {
        let con = |agentes| Marcha { agentes, ..Default::default() };
        let suyo =
            |estado: &str, auto| Agente { rama_de_su_tarea: Some("worktree-auto-x".into()), auto, ..uno("a", estado, false) };
        let mira = |marcha: &Marcha| puede(marcha, "Faro/tarea/x", Some("worktree-auto-x"));
        assert_eq!(mira(&con(None)), Puede::NoSeSabe);
        assert_eq!(mira(&con(Some(vec![]))), Puede::Lanzar);
        for estado in ["trabajando", "esperando", "terminado", "parado", "desconocido"] {
            assert_eq!(mira(&con(Some(vec![suyo(estado, true)]))), Puede::Tiene(estado.into()));
        }
        assert_eq!(mira(&con(Some(vec![uno("a", "trabajando", true)]))), Puede::Lanzar, "el agente es de otra tarea");
        assert_eq!(mira(&con(Some(vec![suyo("trabajando", false)]))), Puede::Lanzar, "esa sesión no la lanzó ManAgents");
        let mut lanzando = con(Some(vec![]));
        lanzando.ocupados.insert("Faro/tarea/x".into());
        assert_eq!(mira(&lanzando), Puede::Lanzando);
    }

    #[test]
    fn tras_lanzar_un_fallo_suelto_no_vuelve_a_ofrecerlo() {
        let mira = |marcha: &Marcha, tarea: &str| puede(marcha, &format!("Faro/tarea/{tarea}"), Some(&format!("auto-{tarea}")));
        let lanzada = || {
            let mut marcha = Marcha { agentes: Some(vec![uno("a", "trabajando", true)]), ..Default::default() };
            marcha.lanzado_sin_ver("Faro/tarea/x".into());
            marcha
        };

        let mut marcha = lanzada();
        assert_eq!(mira(&marcha, "x"), Puede::NoSeSabe, "recién lanzado");
        assert_eq!(mira(&marcha, "y"), Puede::Lanzar, "de las demás se sabe lo mismo que antes");
        assert!(!marcha.no_contesta("Faro"));
        assert_eq!(mira(&marcha, "x"), Puede::NoSeSabe, "un fallo suelto");
        assert_eq!(marcha.agentes.as_ref().map(Vec::len), Some(1), "se queda lo que se sabía");

        // La lista manda, esté o no en ella.
        assert!(marcha.falta_ver_alguno("Faro") && marcha.contesta("Faro") && !marcha.falta_ver_alguno("Faro"));
        assert_eq!(mira(&marcha, "x"), Puede::Lanzar, "ya no está");
        marcha.agentes = Some(vec![Agente { rama_de_su_tarea: Some("auto-x".into()), ..uno("b", "trabajando", true) }]);
        assert_eq!(mira(&marcha, "x"), Puede::Tiene("trabajando".into()));

        // Al mirar otro proyecto y volver no se sabe nada, y el fallo tampoco lo ofrece. Los del otro no cuentan.
        let mut marcha = lanzada();
        marcha.olvidar();
        for _ in 0..5 {
            marcha.no_contesta("Faro 2");
            assert!(!marcha.contesta("Faro 2"));
        }
        marcha.olvidar();
        assert!(!marcha.no_contesta("Faro"));
        assert_eq!((mira(&marcha, "x"), mira(&marcha, "y")), (Puede::NoSeSabe, Puede::NoSeSabe), "nada de ninguna");
        marcha.agentes = Some(vec![]);
        assert_eq!((mira(&marcha, "x"), mira(&marcha, "y")), (Puede::NoSeSabe, Puede::Lanzar));

        // Si no deja de fallar, no se queda así para siempre.
        assert!(!marcha.no_contesta("Faro"));
        assert_eq!(mira(&marcha, "x"), Puede::NoSeSabe);
        assert!(marcha.no_contesta("Faro"), "hay que repasar su botón");
        assert_eq!(mira(&marcha, "x"), Puede::Lanzar, "al tercer fallo seguido");
    }

    #[test]
    fn se_relee_la_boveda_cuando_un_agente_acaba() {
        let con = |estado| Marcha { agentes: Some(vec![uno("a", estado, true)]), ..Default::default() };
        let antes = [uno("a", "trabajando", true)];
        assert!(con("terminado").hay_que_releer(Some(&antes), &[]));
        assert!(!con("trabajando").hay_que_releer(Some(&antes), &[]));
        assert!(!con("terminado").hay_que_releer(Some(&[uno("a", "parado", false)]), &[]), "ya no trabajaba");
        let esperaba = [uno("a", "esperando", true)];
        assert!(con("terminado").hay_que_releer(Some(&esperaba), &[]), "acabó sin volver a verse trabajando");
        assert!(
            !con("esperando").hay_que_releer(Some(&esperaba), &[]) && !con("trabajando").hay_que_releer(Some(&esperaba), &[])
        );

        // Al preguntar por primera vez: solo si hay una tarea por revisar que aún no enlaza su informe.
        let tarea = |borrador: Option<&str>| Tarea {
            linea: 1,
            ambito: String::new(),
            texto: "x".into(),
            debajo: String::new(),
            hecha: false,
            auto: false,
            revisar: true,
            rama: None,
            informe: None,
            borrador: borrador.map(Into::into),
        };
        assert!(con("terminado").hay_que_releer(None, &[tarea(None)]));
        assert!(!con("terminado").hay_que_releer(None, &[tarea(Some("a"))]));
        assert!(!con("trabajando").hay_que_releer(None, &[tarea(None)]));
    }

    /// Las notas de un proyecto con una tarea `#auto`, vueltas a pintar.
    fn pintar(donde: &gtk::Box, marcha: &Rc<RefCell<Marcha>>, acciones: &Acciones) {
        let detalle = serde_json::from_value(serde_json::json!({
            "nombre": "Faro", "resumen": "", "estado": "", "ruta": "/x", "existe": true, "tiene_ficha": true,
            "servicios": 0, "sesiones": [], "planetas": [], "archivadas": 0, "ficha": "", "bitacora": [],
            "arranque": null, "seguir_por": null, "actualizada": null, "herramientas": [],
            "herramienta": "claude-code",
            "tareas": [{"linea": 7, "ambito": "", "texto": "Ordenar los muelles", "hecha": false, "auto": true, "revisar": false}],
        }));
        vaciar(donde);
        donde.append(&crate::notas::tareas(&detalle.unwrap(), "", marcha, acciones));
    }

    fn pulsar(donde: &gtk::Box, nombre: &str) {
        let boton = crate::piezas::buscar_por_nombre(donde.upcast_ref(), nombre).and_downcast::<gtk::Button>();
        boton.unwrap_or_else(|| panic!("no está «{nombre}»")).emit_clicked();
    }

    fn vivos(marcha: &Rc<RefCell<Marcha>>) -> usize {
        marcha.borrow().lanzadores.0.borrow().iter().filter(|uno| uno.strong_count() > 0).count()
    }

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn al_repintar_se_sueltan_los_botones_de_antes() {
        let marcha = Rc::new(RefCell::new(Marcha { agentes: Some(vec![]), ..Default::default() }));
        let (donde, lanzados) = (columna(0, &[]), Rc::new(Cell::new(0)));
        // Al lanzar se repinta todo: el botón que se acaba de pulsar se va a mitad de su propia pulsación.
        let (suya, cuantos) = (donde.downgrade(), lanzados.clone());
        let acciones: Acciones = Rc::new(move |accion| {
            assert!(matches!(accion, Accion::Lanzar { linea: 7, .. }));
            cuantos.set(cuantos.get() + 1);
            vaciar(&suya.upgrade().unwrap());
        });
        for _ in 0..20 {
            pintar(&donde, &marcha, &acciones);
        }
        assert_eq!(vivos(&marcha), 1, "en reposo");
        assert_eq!(marcha.borrow().lanzadores.0.borrow().len(), 1, "los que se fueron siguen apuntados");
        pulsar(&donde, "agente-7");
        pintar(&donde, &marcha, &acciones);
        assert_eq!(vivos(&marcha), 1, "con la elección abierta");
        pulsar(&donde, "agente-7");
        pulsar(&donde, "por-defecto");
        assert_eq!((lanzados.get(), vivos(&marcha)), (1, 0), "al lanzarlo");
        // El que se ve sigue siendo de su caja: se pone al día.
        pintar(&donde, &marcha, &acciones);
        marcha.borrow_mut().ocupados.insert("Faro/tarea/Ordenar los muelles".into());
        repasar(&marcha);
        let boton = crate::piezas::buscar_por_nombre(donde.upcast_ref(), "agente-7").unwrap();
        assert!(!boton.is_sensitive(), "no dice que se está lanzando");
    }

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn el_bloque_dice_de_quien_no_se_sabe_y_por_que_aunque_no_haya_ninguno() {
        fn textos(de: &gtk::Widget) -> String {
            let suyo = de.downcast_ref::<gtk::Label>().map(|uno| uno.text().to_string() + "\n").unwrap_or_default();
            let hijos = std::iter::successors(de.first_child(), |hijo| hijo.next_sibling());
            suyo + &hijos.map(|hijo| textos(&hijo)).collect::<String>()
        }
        let acciones: Acciones = Rc::new(|_| {});
        let mut marcha = Marcha::default();
        assert!(bloque("Faro", &marcha, &acciones).is_none(), "aún no se ha preguntado");
        for agentes in [vec![], vec![de("claude-code", "a", "2026-01-01T00:00:00Z")]] {
            let fallo = FalloDeAgentes { herramienta: "opencode".into(), motivo: "exit <1> & nada".into() };
            marcha.olvidar();
            marcha.poner_agentes(agentes, vec![fallo]);
            let visto = textos(&bloque("Faro", &marcha, &acciones).unwrap());
            assert!(visto.contains("OpenCode") && visto.contains("exit <1> & nada"), "{visto}");
        }
        marcha.poner_agentes(vec![], vec![]);
        assert!(bloque("Faro", &marcha, &acciones).is_none(), "no hay ninguno, y se sabe");
    }

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn un_boton_que_ya_no_se_ve_no_se_rompe_al_ponerlo_al_dia() {
        let marcha = Rc::new(RefCell::new(Marcha { agentes: Some(vec![]), ..Default::default() }));
        let donde = columna(0, &[]);
        pintar(&donde, &marcha, &(Rc::new(|_| {}) as Acciones));
        let suyo = marcha.borrow().lanzadores.0.borrow()[0].upgrade().unwrap();
        vaciar(&donde);
        assert!(suyo.caja.upgrade().is_none(), "su caja sigue viva");
        suyo.elegir();
        suyo.repasar();
        suyo.reposo();
    }
}
