//! La ventana donde se leen el registro de un servicio o de un agente y los informes. Se vuelve a pedir lo que enseña
//! mientras está abierta (`marcha.rs` · `preguntar`), sin mover lo que se está leyendo.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::Arc;

use adw::prelude::*;
use gtk::{gdk, glib};

use crate::agentes::{aspecto, otro_fallo, sin_noticias_de};
use crate::cambios::{resumen, DeRama};
use crate::datos::{self, Guardado};
use crate::dialogo::{decir, Dialogo};
use crate::http::{con_consulta, Cliente, Fallo};
use crate::idioma::{self, t, t_con};
use crate::md::{self, Apunte, Bloque, Clase, DeInforme, Elemento};
use crate::notas::{con_su_marca, markdown, poner_bloque};
use crate::piezas::{
    bajado, boton, boton_con, columna, dar_el_teclado, etiqueta, fila, icono, parrafo, trazos, vaciar, Renglones, CORAL, TINTA_3,
    VERDE,
};
use crate::ventana::{pedir_con_tope, Acciones, TOPE_DE_AGENTES, TOPE_DE_SERVICIOS};

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum De {
    Servicio,
    Agente,
    Informe,
    Cambios,
}

/// De qué agente es un informe: se dice con su id o, si está guardado, con su fichero.
#[derive(Debug, Clone)]
pub struct DeQuien {
    proyecto: String,
    tarea: String,
    cual: (&'static str, String),
    /// Si se abrió desde la lista de guardados, para volver a ella y a su registro.
    guardado: Option<Guardado>,
}

impl DeQuien {
    pub fn agente(proyecto: &str, tarea: &str, id: &str) -> DeQuien {
        DeQuien { proyecto: proyecto.into(), tarea: tarea.into(), cual: ("id", id.into()), guardado: None }
    }

    pub fn fichero(proyecto: &str, tarea: &str, fichero: &str) -> DeQuien {
        DeQuien { proyecto: proyecto.into(), tarea: tarea.into(), cual: ("fichero", fichero.into()), guardado: None }
    }
}

/// Qué se lee: de dónde sale y cómo se presenta.
#[derive(Debug, Clone)]
pub struct Lectura {
    pub de: De,
    pub titulo: String,
    pub pie: String,
    pub ruta: String,
}

impl Lectura {
    pub fn de_servicio(proyecto: &str, servicio: &datos::Servicio) -> Lectura {
        Lectura {
            de: De::Servicio,
            titulo: t_con("Registro de {servicio}", &[("servicio", &servicio.nombre)]),
            pie: if servicio.tipo == "compose" {
                t("Las últimas líneas de cada contenedor. Se actualiza solo.")
            } else {
                t("Las últimas líneas de su diario en systemd. Se actualiza solo.")
            },
            ruta: con_consulta("/api/registro", &[("nombre", proyecto), ("servicio", &servicio.id)]),
        }
    }

    pub fn de_agente(proyecto: &str, agente: &datos::Agente) -> Lectura {
        Lectura {
            de: De::Agente,
            titulo: o_en_segundo_plano(&agente.tarea),
            pie: t("Lo que se le encargó, lo que ha ido diciendo y las herramientas que ha usado. Se actualiza solo."),
            ruta: con_consulta("/api/agente", &[("nombre", proyecto), ("id", &agente.id)]),
        }
    }

    fn cambios(quien: &DeQuien) -> Lectura {
        Lectura {
            de: De::Cambios,
            titulo: t_con("Cambios · {titulo}", &[("titulo", &o_en_segundo_plano(&quien.tarea))]),
            pie: String::new(),
            ruta: con_consulta("/api/cambios", &[("nombre", &quien.proyecto), (quien.cual.0, &quien.cual.1)]),
        }
    }

    fn informe(quien: &DeQuien) -> Lectura {
        Lectura {
            de: De::Informe,
            titulo: t_con("Informe · {titulo}", &[("titulo", &o_en_segundo_plano(&quien.tarea))]),
            pie: t(
                "Lo escribe ManAgents con la sesión, git y la bóveda; las afirmaciones del agente llevan la marca de su prueba.",
            ),
            ruta: con_consulta("/api/informe", &[("nombre", &quien.proyecto), (quien.cual.0, &quien.cual.1)]),
        }
    }

    fn registro_guardado(proyecto: &str, guardado: &Guardado) -> Lectura {
        Lectura {
            de: De::Agente,
            titulo: t_con("Registro · {tarea}", &[("tarea", &guardado.tarea)]),
            pie: t("Lo que se le encargó, lo que fue diciendo y las herramientas que usó, tal como estaba al conservarlo."),
            ruta: con_consulta("/api/informe", &[("nombre", proyecto), ("fichero", &guardado.fichero), ("registro", "1")]),
        }
    }

    async fn pedir(&self, cliente: &Arc<Cliente>) -> Result<Leido, Fallo> {
        let (ruta, pie) = (self.ruta.clone(), self.pie.clone());
        match self.de {
            De::Cambios => pedir_con_tope(cliente, ruta, TOPE_DE_AGENTES).await.map(|datos| Leido::Cambios(Box::new(datos))),
            De::Informe => pedir_con_tope::<datos::Informe>(cliente, ruta, TOPE_DE_AGENTES).await.map(|informe| {
                let donde = donde_esta(&informe);
                Leido::Texto(informe.informe, if donde.is_empty() { pie } else { format!("{pie} {donde}") })
            }),
            De::Servicio | De::Agente => {
                let tope = if self.de == De::Servicio { TOPE_DE_SERVICIOS } else { TOPE_DE_AGENTES };
                pedir_con_tope::<datos::Registro>(cliente, ruta, tope).await.map(|leido| Leido::Texto(leido.registro, pie))
            }
        }
    }
}

/// Lo que ha llegado.
enum Leido {
    /// Con lo que va al pie.
    Texto(String, String),
    Cambios(Box<datos::Cambios>),
}

/// Lo que se lee en la ventana y cómo va su consulta. Cada vez que se abre algo es otra, aunque sea lo mismo.
struct Leyendose {
    lectura: Lectura,
    preguntando: Cell<bool>,
    /// Las consultas que han fallado seguidas y el motivo de la última.
    fallos: RefCell<Option<(u32, String)>>,
}

fn o_en_segundo_plano(tarea: &str) -> String {
    if tarea.is_empty() {
        t("Sesión en segundo plano")
    } else {
        tarea.into()
    }
}

pub struct Registro {
    dialogo: Dialogo,
    pie: gtk::Label,
    /// Que lo que se lee ha dejado de llegar, y por qué.
    falta: gtk::Label,
    cliente: Arc<Cliente>,
    acciones: Acciones,
    /// Lo que se está leyendo; con la lista de guardados, nada.
    lectura: RefCell<Option<Rc<Leyendose>>>,
    /// Lo último que se ha puesto; `None` mientras no llega nada.
    puesto: RefCell<Option<String>>,
    apuntes: RefCell<Vec<Apunte>>,
    /// Los cambios que se están leyendo.
    rama: RefCell<Option<Rc<DeRama>>>,
    /// Se está leyendo el final: lo que llegue nuevo se sigue.
    al_final: Cell<bool>,
    guardados: RefCell<(String, Vec<Guardado>)>,
}

impl Registro {
    /// La abre vacía. `al_cerrar`, cuando se va.
    pub fn nuevo(
        ventana: &impl IsA<gtk::Widget>,
        cliente: Arc<Cliente>,
        acciones: &Acciones,
        al_cerrar: impl Fn() + 'static,
    ) -> Rc<Registro> {
        let dialogo = Dialogo::de_alto("", 1088, 740);
        dialogo.desplaza.set_max_content_height(620);
        let cerrar = dialogo.boton_de_cerrar(&t("Cerrar"));
        cerrar.set_widget_name("cerrar");
        let pie = parrafo("", &["menor"]);
        let falta = parrafo("", &["chico", "coral"]);
        falta.set_visible(false);
        let al_pie = columna(2, &[pie.upcast_ref(), falta.upcast_ref()]);
        al_pie.set_hexpand(true);
        al_pie.set_valign(gtk::Align::Center);
        dialogo.pie.append(&fila(16, &[al_pie.upcast_ref(), cerrar.upcast_ref()]));
        let hecho = Rc::new(Registro {
            dialogo,
            pie,
            falta,
            cliente,
            acciones: acciones.clone(),
            lectura: RefCell::default(),
            puesto: RefCell::default(),
            apuntes: RefCell::default(),
            rama: RefCell::default(),
            al_final: Cell::new(false),
            guardados: RefCell::default(),
        });
        // Lo nuevo ocupa su sitio un momento después de ponerlo: entonces cambia lo que mide todo, y es cuando se baja.
        let suyo = Rc::downgrade(&hecho);
        hecho.dialogo.desplaza.vadjustment().connect_changed(move |medida| {
            if suyo.upgrade().is_some_and(|suyo| suyo.al_final.get()) {
                medida.set_value(medida.upper() - medida.page_size());
            }
        });
        let suyo = Rc::downgrade(&hecho);
        hecho.dialogo.desplaza.vadjustment().connect_value_changed(move |medida| {
            if let Some(suyo) = suyo.upgrade().filter(|suyo| suyo.al_final.get()) {
                suyo.al_final.set(medida.value() + medida.page_size() >= medida.upper() - 30.0);
            }
        });
        // Dentro no hay nada que coja el teclado: las teclas de moverse valen desde cualquier botón.
        let (teclas, desplaza) = (gtk::EventControllerKey::new(), hecho.dialogo.desplaza.downgrade());
        let suyo = Rc::downgrade(&hecho);
        teclas.connect_key_pressed(move |_, tecla, _, con| {
            if con.contains(gdk::ModifierType::CONTROL_MASK) && matches!(tecla, gdk::Key::c | gdk::Key::C) {
                let rama = suyo.upgrade().and_then(|suyo| suyo.rama.borrow().clone());
                let copiado = rama.is_some_and(|rama| rama.copiar());
                return if copiado { glib::Propagation::Stop } else { glib::Propagation::Proceed };
            }
            let (Some(cuanto), Some(desplaza)) = (cuanto_mueve(tecla), desplaza.upgrade()) else {
                return glib::Propagation::Proceed;
            };
            desplaza.emit_by_name::<bool>("scroll-child", &[&cuanto, &false]);
            glib::Propagation::Stop
        });
        hecho.dialogo.nodo.add_controller(teclas);
        hecho.dialogo.nodo.connect_closed(move |_| al_cerrar());
        hecho.dialogo.nodo.set_focus(Some(&cerrar));
        hecho.dialogo.nodo.present(Some(ventana));
        hecho
    }

    fn poner_titulo(&self, titulo: &str, pie: &str) {
        self.dialogo.titulo.set_text(titulo);
        self.dialogo.nodo.set_title(titulo);
        self.pie.set_text(pie);
    }

    /// Si el teclado lo tiene algo que se va a quitar pasa al botón de cerrar: si no, la ventana lo sigue dando por suyo.
    fn soltar_el_teclado(&self, de: &gtk::Box) {
        let foco = de.root().and_then(|raiz| raiz.focus());
        if foco.is_some_and(|foco| foco.is_ancestor(de)) {
            dar_el_teclado(&self.dialogo.pie, "cerrar");
        }
    }

    fn vaciar(&self) {
        self.soltar_el_teclado(&self.dialogo.cuerpo);
        vaciar(&self.dialogo.cuerpo);
        self.apuntes.borrow_mut().clear();
    }

    /// Los botones de arriba, para ir de un informe a los cambios de su rama, a su registro y a los demás.
    fn poner_nav(&self, nav: &[gtk::Button]) {
        self.soltar_el_teclado(&self.dialogo.nav);
        vaciar(&self.dialogo.nav);
        nav.iter().for_each(|boton| self.dialogo.nav.append(boton));
        self.dialogo.nav.set_visible(!nav.is_empty());
    }

    /// Empieza a leer otra cosa.
    pub fn leer(self: &Rc<Self>, lectura: Lectura) {
        self.empezar(lectura, &[]);
    }

    fn empezar(self: &Rc<Self>, lectura: Lectura, nav: &[gtk::Button]) {
        self.poner_titulo(&lectura.titulo, &lectura.pie);
        self.vaciar();
        self.poner_nav(nav);
        self.dialogo.cuerpo.append(&parrafo(&t("Leyendo…"), &["menor"]));
        self.puesto.replace(None);
        decir(&self.falta, None);
        // De un registro interesa el final; un informe se lee desde el principio.
        self.al_final.set(matches!(lectura.de, De::Servicio | De::Agente));
        self.rama
            .replace((lectura.de == De::Cambios).then(|| DeRama::nueva(self.cliente.clone(), &self.acciones, &lectura.ruta)));
        self.dialogo.desplaza.vadjustment().set_value(0.0);
        let una = Leyendose { lectura, preguntando: Cell::new(false), fallos: RefCell::default() };
        self.lectura.replace(Some(Rc::new(una)));
        self.releer();
    }

    /// Pide otra vez lo que se está leyendo y pone lo que haya cambiado, sin que nadie lo espere. Mientras una consulta espera
    /// no se hace otra.
    pub fn releer(self: &Rc<Self>) {
        let una = self.lectura.borrow().clone().filter(|una| !una.preguntando.replace(true));
        let Some(una) = una else { return };
        // No sujeta la ventana: al cerrarla se va, aunque no hayan contestado.
        let (cliente, suyo) = (self.cliente.clone(), Rc::downgrade(self));
        glib::spawn_future_local(async move {
            // La misma, aún abierta y sin haberse ido a otra cosa: lo que llega tarde no se pinta.
            let sigue =
                || suyo.upgrade().filter(|suyo| suyo.lectura.borrow().as_ref().is_some_and(|esta| Rc::ptr_eq(esta, &una)));
            let leido = una.lectura.pedir(&cliente).await;
            if let Ok(Leido::Cambios(datos)) = &leido {
                let rama = sigue().and_then(|suyo| suyo.rama.borrow().clone());
                if let Some(rama) = rama {
                    rama.preparar(datos).await;
                }
            }
            una.preguntando.set(false);
            let Some(suyo) = sigue() else { return };
            match leido {
                Err(fallo) => suyo.poner_fallo(&una, &fallo),
                Ok(leido) => {
                    una.fallos.replace(None);
                    decir(&suyo.falta, None);
                    suyo.poner_leido(una.lectura.de, leido);
                }
            }
        });
    }

    fn poner_leido(&self, de: De, leido: Leido) {
        match leido {
            Leido::Texto(texto, pie) => {
                self.pie.set_text(&pie);
                if self.puesto.borrow().as_ref() != Some(&texto) {
                    self.poner(de, &texto);
                    self.puesto.replace(Some(texto));
                }
            }
            Leido::Cambios(datos) => {
                let Some(rama) = self.rama.borrow().clone() else { return };
                self.pie.set_text(&resumen(&datos));
                if rama.nodo.parent().is_none() {
                    self.vaciar();
                    self.dialogo.cuerpo.append(&rama.nodo);
                    self.puesto.replace(Some(String::new()));
                }
                rama.poner(*datos);
            }
        }
    }

    /// Como en los servicios: si aún no se ha leído nada se dice enseguida, en su sitio; si ya se leía algo se queda, y se dice
    /// al pie cuando el fallo dura.
    fn poner_fallo(&self, una: &Leyendose, fallo: &Fallo) {
        otro_fallo(&mut una.fallos.borrow_mut(), fallo.to_string());
        let leido = self.puesto.borrow().is_some();
        let falta = sin_noticias_de(&una.fallos.borrow(), leido.then_some(true));
        if leido {
            decir(&self.falta, falta.as_deref());
        } else {
            self.vaciar();
            let falta = glib::markup_escape_text(&falta.unwrap_or_default());
            self.dialogo.cuerpo.append(&parrafo(&falta, &["texto", "coral"]));
        }
    }

    pub fn cerrar(&self) {
        self.dialogo.nodo.close();
    }

    fn poner(&self, de: De, texto: &str) {
        let cuerpo = &self.dialogo.cuerpo;
        if de != De::Informe && texto.trim().is_empty() {
            self.vaciar();
            return cuerpo.append(&parrafo(&t("Todavía no ha escrito nada."), &["texto", "secundario"]));
        }
        match de {
            De::Servicio => {
                self.vaciar();
                let letra = parrafo(&glib::markup_escape_text(texto.trim_end_matches('\n')), &["mono", "secundario"]);
                letra.set_selectable(true);
                letra.set_focusable(false); // con el teclado puesto, la ventana se iría a buscar su principio
                cuerpo.append(&letra);
            }
            De::Informe => {
                self.vaciar();
                cuerpo.append(&informe(texto));
            }
            De::Cambios => {} // los pone `poner_leido`
            De::Agente => {
                // Suele crecer por el final: lo que ya estaba se queda como está.
                let nuevos = md::apuntes(texto, &idioma::actual().encargos);
                let iguales = self.apuntes.borrow().iter().zip(&nuevos).take_while(|(antes, ahora)| antes == ahora).count();
                if iguales == 0 {
                    self.vaciar();
                } else {
                    while self.apuntes.borrow().len() > iguales {
                        self.apuntes.borrow_mut().pop();
                        cuerpo.remove(&cuerpo.last_child().unwrap());
                    }
                }
                for (i, apunte) in nuevos.iter().enumerate().skip(iguales) {
                    cuerpo.append(&un_apunte(apunte, i == 0));
                }
                self.apuntes.replace(nuevos);
            }
        }
    }

    // ---------- Los guardados en `Informes/` ----------

    pub fn ver_guardados(self: &Rc<Self>, proyecto: &str, guardados: Vec<Guardado>) {
        self.guardados.replace((proyecto.into(), guardados));
        self.pintar_guardados();
    }

    fn pintar_guardados(self: &Rc<Self>) {
        self.lectura.replace(None);
        decir(&self.falta, None);
        self.al_final.set(false);
        self.vaciar();
        self.poner_nav(&[]);
        self.dialogo.desplaza.vadjustment().set_value(0.0);
        let guardados = self.guardados.borrow();
        let (proyecto, lista) = &*guardados;
        let de_donde = t_con(
            "Los de {proyecto}, en Informes/ de su carpeta de la bóveda. Llegan con «Conservar», en cada agente.",
            &[("proyecto", proyecto)],
        );
        self.poner_titulo(&t("Informes guardados"), &de_donde);
        for (i, guardado) in lista.iter().enumerate() {
            let (suyo, este) = (Rc::downgrade(self), guardado.clone());
            let ver = boton_con(&un_guardado(guardado), &["tarjeta", "de-guardado"], move || {
                if let Some(suyo) = suyo.upgrade() {
                    suyo.ver_guardado(&este);
                }
            });
            self.dialogo.cuerpo.append(&bajado(if i == 0 { 0 } else { 8 }, ver));
        }
        if let Some(primero) = self.dialogo.cuerpo.first_child() {
            primero.grab_focus();
        }
    }

    fn ver_guardado(self: &Rc<Self>, guardado: &Guardado) {
        let proyecto = self.guardados.borrow().0.clone();
        let quien =
            DeQuien { guardado: Some(guardado.clone()), ..DeQuien::fichero(&proyecto, &guardado.tarea, &guardado.fichero) };
        self.leer_informe(quien, De::Informe);
        dar_el_teclado(&self.dialogo.nav, "nav-guardados");
    }

    /// Su informe, los cambios de su rama o, de uno guardado, su registro, con un botón arriba para cada cosa.
    pub fn leer_informe(self: &Rc<Self>, quien: DeQuien, que: De) {
        let foco = self.dialogo.nav.root().and_then(|raiz| raiz.focus());
        let desde_nav = foco.is_some_and(|foco| foco.is_ancestor(&self.dialogo.nav));
        let lectura = match (que, &quien.guardado) {
            (De::Cambios, _) => Lectura::cambios(&quien),
            (De::Agente, Some(guardado)) => Lectura::registro_guardado(&quien.proyecto, guardado),
            _ => Lectura::informe(&quien),
        };
        self.empezar(lectura, &self.nav_de(&quien, que));
        if desde_nav {
            dar_el_teclado(&self.dialogo.nav, nombre_de_nav(que));
        }
    }

    fn nav_de(self: &Rc<Self>, quien: &DeQuien, vista: De) -> Vec<gtk::Button> {
        let mut nav = Vec::new();
        if quien.guardado.is_some() {
            let suyo = Rc::downgrade(self);
            let volver = boton(Some(trazos::ATRAS), &t("Informes guardados"), &["boton"], move || {
                if let Some(suyo) = suyo.upgrade() {
                    suyo.pintar_guardados();
                }
            });
            volver.set_widget_name("nav-guardados");
            nav.push(volver);
        }
        let mut una = |trazo, texto: String, que: De| {
            let (suyo, este) = (Rc::downgrade(self), quien.clone());
            let ir = boton(Some(trazo), &texto, &["boton"], move || {
                if let Some(suyo) = suyo.upgrade() {
                    suyo.leer_informe(este.clone(), que);
                }
            });
            ir.set_widget_name(nombre_de_nav(que));
            ir.set_accessible_role(gtk::AccessibleRole::ToggleButton);
            let puesta = if que == vista { gtk::AccessibleTristate::True } else { gtk::AccessibleTristate::False };
            ir.update_state(&[gtk::accessible::State::Pressed(puesta)]);
            if que == vista {
                ir.add_css_class("puesta");
            }
            nav.push(ir);
        };
        una(trazos::HECHO, t("Informe"), De::Informe);
        una(trazos::RAMA, t("Cambios"), De::Cambios);
        if quien.guardado.as_ref().is_some_and(|guardado| guardado.registro) {
            una(trazos::DOCUMENTO, t("Registro"), De::Agente);
        }
        nav
    }
}

fn nombre_de_nav(que: De) -> &'static str {
    match que {
        De::Cambios => "nav-cambios",
        De::Agente | De::Servicio => "nav-registro",
        De::Informe => "nav-informe",
    }
}

fn cuanto_mueve(tecla: gdk::Key) -> Option<gtk::ScrollType> {
    Some(match tecla {
        gdk::Key::Page_Up => gtk::ScrollType::PageUp,
        gdk::Key::Page_Down => gtk::ScrollType::PageDown,
        gdk::Key::Home => gtk::ScrollType::Start,
        gdk::Key::End => gtk::ScrollType::End,
        _ => return None,
    })
}

fn un_guardado(guardado: &Guardado) -> gtk::Box {
    let datos = Renglones::nuevos(12, 4);
    datos.add_css_class("menor");
    let con_icono = |trazo, texto: &str| fila(4, &[icono(trazo, 12).upcast_ref(), etiqueta(texto, &[]).upcast_ref()]);
    if let Some(cuando) = &guardado.cuando {
        datos.append(&con_icono(trazos::RELOJ, &t_con("Lanzado el {cuando}", &[("cuando", cuando)])));
    }
    if guardado.ilegible.is_none() {
        let (estado, _, _, tono) = aspecto(guardado.estado.as_deref().unwrap_or_default());
        datos.append(&etiqueta(&estado, &["negrita", tono]));
        match &guardado.conservado {
            Some(conservado) => {
                datos.append(&etiqueta(&t_con("Conservado el {conservado}", &[("conservado", conservado)]), &["verde"]))
            }
            None => datos.append(&etiqueta(&t("Guardado sin conservar"), &[])),
        }
    }
    if guardado.registro {
        datos.append(&con_icono(trazos::DOCUMENTO, &t("con registro")));
    }
    let tarea = parrafo(&glib::markup_escape_text(&guardado.tarea), &["texto", "negrita"]);
    let hecha = columna(4, &[tarea.upcast_ref(), datos.upcast_ref()]);
    if let Some(motivo) = &guardado.ilegible {
        hecha.append(&parrafo(&glib::markup_escape_text(motivo), &["chico", "coral"]));
    }
    hecha
}

fn donde_esta(informe: &datos::Informe) -> String {
    let guardado = informe.guardado.as_deref().unwrap_or_default();
    match informe.estado.as_str() {
        "conservado" => t_con("Conservado en {guardado}.", &[("guardado", &guardado)]),
        "guardado" => t_con("Guardado en {guardado}, sin conservar.", &[("guardado", &guardado)]),
        "trabajando" => t("Aún no se guarda: el agente sigue trabajando."),
        "borrador" => t("Sin conservar: llegará a Informes/ del proyecto cuando pulses «Conservar» en el agente."),
        _ => String::new(),
    }
}

/// Lo que dice el agente es el título de lo que hace después.
fn un_apunte(apunte: &Apunte, primero: bool) -> gtk::Widget {
    let hora = etiqueta(&apunte.hora, &["mono", "apagado"]);
    hora.set_size_request(74, -1);
    hora.set_valign(gtk::Align::Start);
    let escapado = glib::markup_escape_text(&apunte.texto);
    let (texto, clase): (gtk::Widget, _) = match apunte.clase {
        Clase::Texto => (markdown(&apunte.texto, false, None), "de-texto"),
        Clase::Encargo => {
            let nombre = etiqueta(&apunte.nombre, &["texto", "negrita", "oro"]);
            let texto = parrafo(&escapado, &["texto", "secundario"]);
            (columna(0, &[nombre.upcast_ref(), texto.upcast_ref()]).upcast(), "de-encargo")
        }
        Clase::Herramienta => {
            let nombre = glib::markup_escape_text(&apunte.nombre);
            let suyo = format!("<span color='#a9c4ff' weight='600'>{nombre}</span>  {escapado}");
            (parrafo(&suyo, &["mono", "apagado"]).upcast(), "de-herramienta")
        }
        Clase::Error => (parrafo(&format!("<b>✗</b> {escapado}"), &["mono", "coral"]).upcast(), "de-error"),
    };
    texto.set_hexpand(true);
    let hecho = fila(0, &[hora.upcast_ref(), &texto]);
    hecho.add_css_class("apunte");
    hecho.add_css_class(clase);
    if primero {
        hecho.add_css_class("primero");
    }
    hecho.upcast()
}

/// Lo medido va en dos columnas, su rótulo y su valor, y lo que cuelga de él, bajo el valor. Cada afirmación del agente es
/// el título de su prueba, con su marca en color.
fn informe(texto: &str) -> gtk::Widget {
    let todo = columna(10, &[]);
    for (i, bloque) in md::bloques(texto).into_iter().enumerate() {
        match bloque {
            Bloque::Titulo(1, _) if i == 0 => {}
            Bloque::Lista(false, elementos) => todo.append(&lista_de_informe(&elementos)),
            otro => poner_bloque(&todo, otro, None),
        }
    }
    todo.upcast()
}

const DE_ROTULO: i32 = 208;

fn lista_de_informe(elementos: &[Elemento]) -> gtk::Box {
    let lista = columna(0, &[]);
    let mut con_rotulo = false;
    for elemento in elementos {
        let (nivel, texto) = (elemento.nivel as i32, &elemento.texto);
        if nivel > 0 || elemento.numero.is_some() {
            let suyo = match elemento.numero {
                Some(_) => con_su_marca(elemento).upcast::<gtk::Widget>(),
                None => parrafo(&md::en_linea(texto), &["texto", "secundario"]).upcast(),
            };
            suyo.set_margin_start(if con_rotulo && nivel > 0 { DE_ROTULO + 19 * (nivel - 1) } else { 19 * nivel });
            suyo.set_margin_bottom(8);
            lista.append(&suyo);
            continue;
        }
        let entero = fila(0, &[]);
        let de_que = md::de_informe(texto);
        con_rotulo = matches!(de_que, DeInforme::Medido(..));
        match de_que {
            DeInforme::Medido(rotulo, valor) => {
                let rotulo = parrafo(&glib::markup_escape_text(rotulo), &["texto", "negrita"]);
                rotulo.set_valign(gtk::Align::Start);
                let ancho = DE_ROTULO - 16;
                let rotulo = adw::Clamp::builder()
                    .child(&rotulo)
                    .maximum_size(ancho)
                    .tightening_threshold(ancho)
                    .width_request(ancho)
                    .margin_end(16)
                    .build();
                let valor = parrafo(&md::en_linea(valor), &["texto", "secundario"]);
                valor.set_hexpand(true);
                valor.set_valign(gtk::Align::Start);
                entero.append(&rotulo);
                entero.append(&valor);
                entero.add_css_class("de-informe");
            }
            DeInforme::Afirmado(numero, marca, texto) => {
                let tono = match marca {
                    '✓' => VERDE,
                    '✗' => CORAL,
                    _ => TINTA_3,
                };
                let texto = format!("<b>{numero}</b> <span color='{tono}' weight='700'>{marca}</span> {}", md::en_linea(texto));
                entero.append(&parrafo(&texto, &["texto", "media"]));
                entero.add_css_class("afirmacion");
            }
            DeInforme::Suelto(texto) => {
                entero.append(&parrafo(&md::en_linea(texto), &["texto", "secundario"]));
                entero.add_css_class("de-informe");
            }
        }
        if lista.first_child().is_none() {
            entero.add_css_class("primero");
        }
        lista.append(&entero);
    }
    lista
}

#[cfg(test)]
mod pruebas {
    use super::*;
    use crate::dialogo::pruebas::{esperar, pulsar, servidor, todos};

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn al_cerrarla_se_suelta_entera_aunque_no_hayan_contestado() {
        adw::init().unwrap();
        let ventana = adw::Window::builder().default_width(900).default_height(700).content(&columna(0, &[])).build();
        ventana.present();
        let cambios =
            r#"{"rama": "x", "base": "a", "punta": "b", "commits": 1, "posteriores": 0, "sin_commit": 0, "ficheros": []}"#;
        for (que, cuerpo) in
            [(De::Agente, r#"{"registro": "x"}"#), (De::Informe, r#"{"informe": "x", "estado": ""}"#), (De::Cambios, cambios)]
        {
            let (cliente, llegada, contestar) = servidor();
            let cerradas = Rc::new(Cell::new(0));
            let suya = cerradas.clone();
            let abierto =
                Registro::nuevo(&ventana, cliente.clone(), &(Rc::new(|_| {}) as Acciones), move || suya.set(suya.get() + 1));
            match que {
                De::Agente => abierto.leer(Lectura { de: que, titulo: "x".into(), pie: "x".into(), ruta: "/x".into() }),
                _ => abierto.leer_informe(DeQuien::agente("Faro", "Una", "a"), que),
            }
            let dialogo = ventana.visible_dialog().expect("no se abre");
            assert!(esperar(|| llegada.try_recv().is_ok()), "{que:?}: no pregunta");
            let suyos: Vec<_> = todos(dialogo.upcast_ref()).iter().map(|uno| uno.downgrade()).collect();
            let (suyo, rama) = (Rc::downgrade(&abierto), abierto.rama.borrow().as_ref().map(Rc::downgrade));
            assert_eq!(rama.is_some(), que == De::Cambios);
            pulsar(&dialogo, &["Cerrar"]);
            drop((dialogo, abierto));
            let sueltos = || suyos.iter().all(|uno| uno.upgrade().is_none()) && suyo.upgrade().is_none();
            assert!(esperar(sueltos), "{que:?}: sigue viva con la consulta en marcha");
            assert!(rama.is_none_or(|rama| rama.upgrade().is_none()), "sus cambios siguen vivos");
            assert_eq!(cerradas.get(), 1, "{que:?}: veces que avisa");
            contestar.send(Some((200, cuerpo))).unwrap();
            assert!(esperar(|| Arc::strong_count(&cliente) == 1), "{que:?}: el cliente sigue en uso");
            assert!(ventana.visible_dialog().is_none(), "{que:?}: ha vuelto a abrirse");
        }
        ventana.destroy();
    }

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn lo_que_llega_tarde_no_se_pinta_en_lo_que_se_ha_abierto_despues() {
        adw::init().unwrap();
        let ventana = adw::Window::builder().default_width(900).default_height(700).content(&columna(0, &[])).build();
        ventana.present();
        for despues in [None, Some("Cambios")] {
            let (cliente, llegada, contestar) = servidor();
            let abierto = Registro::nuevo(&ventana, cliente.clone(), &(Rc::new(|_| {}) as Acciones), || {});
            abierto.leer_informe(DeQuien::agente("Faro", "Una", "a"), De::Informe);
            let dialogo = ventana.visible_dialog().expect("no se abre");
            assert!(esperar(|| llegada.try_recv().is_ok()), "no pregunta");
            despues.iter().for_each(|boton| pulsar(&dialogo, &[*boton]));
            contestar.send(Some((200, r#"{"informe": "Lo del informe", "estado": ""}"#))).unwrap();
            let se_lee = || {
                let textos = todos(dialogo.upcast_ref()).into_iter().filter_map(|uno| uno.downcast::<gtk::Label>().ok());
                textos.into_iter().any(|uno| uno.text() == "Lo del informe")
            };
            assert_eq!(esperar(se_lee), despues.is_none(), "después se ha abierto {despues:?}");
            abierto.cerrar();
            assert!(esperar(|| ventana.visible_dialog().is_none()), "no se cierra");
        }
        ventana.destroy();
    }

    /// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica.
    #[gtk::test]
    #[ignore]
    fn de_uno_guardado_que_no_se_puede_leer_se_dice_por_que_y_no_como_acabo() {
        adw::init().unwrap();
        let textos = |ilegible: Option<&str>| -> Vec<String> {
            let guardado = Guardado {
                fichero: "a.md".into(),
                tarea: "a".into(),
                estado: None,
                cuando: None,
                conservado: None,
                registro: false,
                ilegible: ilegible.map(Into::into),
            };
            let suyos = todos(un_guardado(&guardado).upcast_ref()).into_iter();
            suyos.filter_map(|uno| uno.downcast::<gtk::Label>().ok()).map(|uno| uno.text().into()).collect()
        };
        assert_eq!(textos(Some("No se puede leer <a.md>")), ["a", "No se puede leer <a.md>"]);
        assert_eq!(textos(None), ["a".to_owned(), t("No se sabe"), t("Guardado sin conservar")]);
    }
}
