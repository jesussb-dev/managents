//! Los cambios de la rama de un agente: la lista de ficheros y, al abrir cada uno, sus líneas. El diff llega ya
//! interpretado (`managents/cambios.py`); aquí solo se pinta.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::Arc;

use gtk::prelude::*;
use gtk::{glib, graphene, pango};
use serde_json::json;

use crate::datos::{Aprobar, Cambiado, Cambios, DelAgente, Diferencias};
use crate::fusion::{como_va, que_pasara};
use crate::http::{con_consulta, Cliente, Fallo};
use crate::idioma::{cifra, t, t_con};
use crate::piezas::{
    boton, boton_con, color, columna, dar_el_teclado, etiqueta, fila, parrafo, sin_perder_el_teclado, vaciar, Lienzo, CORAL,
    TINTA, TINTA_2, TINTA_3, VERDE,
};
use crate::ventana::{mandar, pedir_con_tope, Accion, Acciones, TOPE_DE_AGENTES};

/// Lo de los lados: `… {suyo}` con las líneas añadidas en verde y las quitadas en coral.
fn cuentas(mas: u64, menos: u64) -> String {
    format!("<span color='{VERDE}'>+{}</span> <span color='{CORAL}'>−{}</span>", cifra(mas), cifra(menos))
}

pub fn resumen(datos: &Cambios) -> String {
    let rama = datos.rama.as_deref().unwrap_or_default();
    let Some(base) = &datos.base else { return rama.into() };
    let base = &base[..base.len().min(8)];
    let de_donde = if rama.is_empty() {
        t_con("Desde {base}", &[("base", &base)])
    } else {
        t_con("{rama}, desde {base}", &[("rama", &rama), ("base", &base)])
    };
    let suma = |cual: fn(&Cambiado) -> Option<u64>| cifra(datos.ficheros.iter().filter_map(cual).sum());
    let commits = if datos.commits == 1 { t("commit") } else { t("commits") };
    let ficheros = if datos.ficheros.len() == 1 { t("fichero") } else { t("ficheros") };
    let (mas, menos) = (suma(|f| f.mas), suma(|f| f.menos));
    format!("{de_donde} · {} {commits} · {} {ficheros} (+{mas} −{menos})", datos.commits, datos.ficheros.len())
}

/// Lo que hay que saber además de los ficheros.
fn notas(datos: &Cambios) -> Vec<String> {
    let mut todas: Vec<String> = datos.aviso.iter().cloned().collect();
    if datos.aviso.is_none() && datos.commits == 0 {
        todas.push(t("El agente no dejó ningún commit en su rama."));
    } else if datos.aviso.is_none() && datos.ficheros.is_empty() {
        todas.push(t("Sus commits no cambian ningún fichero."));
    }
    if let Some(cuantos) = datos.sin_commit.filter(|cuantos| *cuantos > 0) {
        todas.push(t_con("Ficheros que dejó sin commit en su worktree: {cuantos}. Aquí no salen.", &[("cuantos", &cuantos)]));
    }
    if datos.posteriores > 0 {
        let cuantos = datos.posteriores;
        let hueco: &[(&str, &dyn std::fmt::Display)] = &[("cuantos", &cuantos)];
        todas.push(t_con("Commits de la rama de después de su sesión: {cuantos}. No son suyos y aquí no salen.", hueco));
    }
    todas
}

pub struct DeRama {
    pub nodo: gtk::Box,
    /// Si se puede aprobar el trabajo o, ya aprobado, por dónde va.
    aprobar: gtk::Box,
    notas: gtk::Box,
    ficheros: gtk::Box,
    cliente: Arc<Cliente>,
    acciones: Acciones,
    /// El commit por el que se está preguntando: si la rama cambia, se vuelve a preguntar.
    confirmando: RefCell<Option<String>>,
    /// Se ha dicho que sí y aún no ha contestado.
    ocupado: Cell<bool>,
    /// Por qué no se aceptó al decir que sí.
    fallo: RefCell<Option<String>>,
    /// La de la lista; con el fichero y los dos commits, la de sus líneas.
    ruta: String,
    datos: RefCell<Option<Cambios>>,
    /// Las rutas de los que se están leyendo; al empezar, el primero.
    abiertos: RefCell<Option<HashSet<String>>>,
    /// Entre los mismos commits no cambian.
    leidos: RefCell<HashMap<[String; 3], Rc<Diferencias>>>,
    /// El fichero que tiene algo seleccionado: uno a la vez.
    seleccionado: glib::WeakRef<gtk::TextBuffer>,
}

impl DeRama {
    pub fn nueva(cliente: Arc<Cliente>, acciones: &Acciones, ruta: &str) -> Rc<DeRama> {
        let (aprobar, notas, ficheros) = (columna(8, &[]), columna(8, &[]), columna(10, &[]));
        aprobar.add_css_class("recuadro");
        Rc::new(DeRama {
            nodo: columna(12, &[aprobar.upcast_ref(), notas.upcast_ref(), ficheros.upcast_ref()]),
            aprobar,
            notas,
            ficheros,
            cliente,
            acciones: acciones.clone(),
            confirmando: RefCell::default(),
            ocupado: Cell::new(false),
            fallo: RefCell::default(),
            ruta: ruta.into(),
            datos: RefCell::default(),
            abiertos: RefCell::default(),
            leidos: RefCell::default(),
            seleccionado: glib::WeakRef::new(),
        })
    }

    /// Lee lo que hay abierto antes de ponerlo: así se cambia de una vez y no baila lo de debajo.
    pub async fn preparar(&self, datos: &Cambios) {
        let primero = || datos.ficheros.iter().take(1).map(|fichero| fichero.ruta.clone()).collect();
        let abiertos = self.abiertos.borrow_mut().get_or_insert_with(primero).clone();
        for fichero in datos.ficheros.iter().filter(|fichero| abiertos.contains(&fichero.ruta)) {
            let _ = self.leer(datos, &fichero.ruta).await; // el fallo se dice al pintarlo, que lo vuelve a pedir
        }
    }

    /// Solo cambia lo que haya cambiado: lo abierto sigue abierto y lo que se está leyendo no se mueve.
    pub fn poner(self: &Rc<Self>, datos: Cambios) {
        let antes = self.datos.replace(Some(datos.clone()));
        if antes.as_ref() == Some(&datos) {
            return;
        }
        let ancla = self.lo_que_se_ve();
        self.pintar_aprobar();
        vaciar(&self.notas);
        let notas = notas(&datos);
        notas.iter().for_each(|nota| self.notas.append(&parrafo(&glib::markup_escape_text(nota), &["texto", "secundario"])));
        self.notas.set_visible(!notas.is_empty());
        let los_mismos = antes
            .is_some_and(|antes| (&antes.base, &antes.punta, &antes.ficheros) == (&datos.base, &datos.punta, &datos.ficheros));
        if !los_mismos {
            sin_perder_el_teclado(&self.ficheros, || {
                // Si lo tiene un botón que se va, antes hay que soltarlo: la ventana lo seguiría dando por suyo.
                let raiz = self.ficheros.root().filter(|raiz| raiz.focus().is_some_and(|foco| foco.is_ancestor(&self.ficheros)));
                raiz.iter().for_each(|raiz| raiz.set_focus(None::<&gtk::Widget>));
                vaciar(&self.ficheros);
                datos.ficheros.iter().for_each(|fichero| self.ficheros.append(&self.un_fichero(fichero)));
            });
        }
        if let Some((nombre, altura)) = ancla {
            self.dejar_donde_estaba(nombre, altura);
        }
    }

    fn pintar_aprobar(self: &Rc<Self>) {
        let datos = self.datos.borrow().clone();
        let Some((aprobar, punta)) = datos.and_then(|datos| Some((datos.aprobar?, datos.punta?))) else {
            return self.aprobar.set_visible(false);
        };
        self.aprobar.set_visible(true);
        let sin_sitio = sin_perder_el_teclado(&self.aprobar, || {
            // Como con los ficheros: el botón que se va tiene que soltar antes el teclado.
            let raiz = self.aprobar.root().filter(|raiz| raiz.focus().is_some_and(|foco| foco.is_ancestor(&self.aprobar)));
            raiz.iter().for_each(|raiz| raiz.set_focus(None::<&gtk::Widget>));
            vaciar(&self.aprobar);
            self.poner_aprobar(aprobar, punta);
        });
        // El botón que lo tenía ya no está: pasa al de cerrar, o la ventana se quedaría sin atender a Escape.
        if let Some(ventana) = sin_sitio.and_then(|_| self.aprobar.ancestor(adw::Dialog::static_type())) {
            dar_el_teclado(&ventana, "cerrar");
        }
    }

    fn poner_aprobar(self: &Rc<Self>, aprobar: Aprobar, punta: String) {
        let dicho = |texto: &str, clase| parrafo(&glib::markup_escape_text(texto), &["chico", clase]);
        if let Some(estado) = &aprobar.estado {
            self.aprobar.append(&como_va(estado, &self.acciones));
        }
        if let Some(fallo) = self.fallo.borrow().as_ref() {
            self.aprobar.append(&dicho(fallo, "coral"));
        }
        if !aprobar.puede {
            if aprobar.estado.as_ref().is_none_or(|estado| estado.fallida()) {
                let porque = aprobar.porque.unwrap_or_default();
                self.aprobar.append(&dicho(&t_con("No se puede aprobar: {porque}", &[("porque", &porque)]), "secundario"));
            }
            return;
        }
        let uno = |texto: String, nombre: &str, que: fn(&Rc<DeRama>, &Aprobar, &str)| {
            let (suyo, aprobar, punta) = (Rc::downgrade(self), aprobar.clone(), punta.clone());
            let hecho = boton(None, &texto, &["boton", "abierta"], move || {
                if let Some(suyo) = suyo.upgrade() {
                    que(&suyo, &aprobar, &punta);
                }
            });
            hecho.set_widget_name(nombre);
            hecho.set_halign(gtk::Align::Start);
            hecho.set_sensitive(!self.ocupado.get());
            hecho
        };
        if aprobar.estado.as_ref().is_some_and(|estado| estado.commit == punta) {
            // Ya lo aprobó: no se le vuelve a preguntar.
            return self
                .aprobar
                .append(&uno(t("Volver a intentarlo"), "aprobar", |suyo, suya, punta| suyo.dar_el_si(suya, punta)));
        }
        if self.confirmando.borrow().as_ref() != Some(&punta) {
            let preguntar = |suyo: &Rc<DeRama>, _: &Aprobar, punta: &str| suyo.preguntar(Some(punta.into()));
            return self.aprobar.append(&uno(t("Aprobar y fusionar"), "aprobar", preguntar));
        }
        self.aprobar.append(&dicho(&que_pasara(&aprobar), "secundario"));
        let si = uno(t("Sí, aprobar"), "si-aprobar", |suyo, aprobar, punta| suyo.dar_el_si(aprobar, punta));
        let suyo = Rc::downgrade(self);
        let no = boton_con(&etiqueta(&t("Cancelar"), &["enlazado"]), &["suelto"], move || {
            if let Some(suyo) = suyo.upgrade() {
                suyo.preguntar(None);
            }
        });
        no.set_widget_name("no-aprobar");
        self.aprobar.append(&fila(9, &[si.upcast_ref(), no.upcast_ref()]));
    }

    fn preguntar(self: &Rc<Self>, por: Option<String>) {
        let nombre = if por.is_some() { "si-aprobar" } else { "aprobar" };
        self.confirmando.replace(por);
        self.fallo.replace(None);
        self.pintar_aprobar();
        dar_el_teclado(&self.aprobar, nombre);
    }

    /// Lo que tarda (la CI) lo lleva el servidor, que avisa al acabar.
    fn dar_el_si(self: &Rc<Self>, aprobar: &Aprobar, punta: &str) {
        if self.ocupado.replace(true) {
            return;
        }
        self.pintar_aprobar();
        let cuerpo = json!({ "proyecto": aprobar.proyecto, "accion": "fusionar", "id": aprobar.id, "commit": punta });
        let suyo = self.clone();
        glib::spawn_future_local(async move {
            let contestado = mandar::<DelAgente>(&suyo.cliente, "/api/agente", cuerpo).await;
            suyo.ocupado.set(false);
            suyo.confirmando.replace(None);
            suyo.fallo.replace(contestado.err().map(|fallo| fallo.to_string()));
            suyo.pintar_aprobar();
            (suyo.acciones)(Accion::Vigilar);
        });
    }

    fn vista(&self) -> Option<gtk::Viewport> {
        self.nodo.ancestor(gtk::Viewport::static_type()).and_downcast()
    }

    /// El primer fichero que asoma, si se ha bajado, y a qué altura está.
    fn lo_que_se_ve(&self) -> Option<(glib::GString, f32)> {
        let vista = self.vista().filter(|vista| vista.vadjustment().is_some_and(|medida| medida.value() > 0.0))?;
        let mut todos = std::iter::successors(self.ficheros.first_child(), |fichero| fichero.next_sibling());
        todos.find_map(|fichero| {
            let sitio = fichero.compute_bounds(&vista)?;
            (sitio.y() + sitio.height() > 0.0).then(|| (fichero.widget_name(), sitio.y()))
        })
    }

    /// Lo recién puesto tarda unos cuadros en ocupar su sitio: se corrige en cada uno.
    fn dejar_donde_estaba(&self, nombre: glib::GString, altura: f32) {
        let (Some(vista), ficheros) = (self.vista(), self.ficheros.downgrade()) else { return };
        let quedan = Cell::new(8);
        vista.add_tick_callback(move |vista, _| {
            let Some(ficheros) = ficheros.upgrade() else { return glib::ControlFlow::Break };
            let mut todos = std::iter::successors(ficheros.first_child(), |fichero| fichero.next_sibling());
            let suyo = todos.find(|fichero| fichero.widget_name() == nombre);
            let sitio = suyo.and_then(|suyo| suyo.compute_bounds(vista));
            if let (Some(sitio), Some(medida)) = (sitio, vista.vadjustment()) {
                medida.set_value(medida.value() + f64::from(sitio.y() - altura));
            }
            quedan.set(quedan.get() - 1);
            if quedan.get() > 0 {
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });
    }

    async fn leer(&self, datos: &Cambios, ruta: &str) -> Result<Rc<Diferencias>, Fallo> {
        let (base, punta) = (datos.base.clone().unwrap_or_default(), datos.punta.clone().unwrap_or_default());
        let clave = [base.clone(), punta.clone(), ruta.to_string()];
        if let Some(leido) = self.leidos.borrow().get(&clave) {
            return Ok(leido.clone());
        }
        let resto = con_consulta("", &[("ruta", ruta), ("base", &base), ("punta", &punta)]).replacen('?', "&", 1);
        let leido = pedir_con_tope::<Diferencias>(&self.cliente, format!("{}{resto}", self.ruta), TOPE_DE_AGENTES).await?;
        let leido = Rc::new(leido);
        self.leidos.borrow_mut().insert(clave, leido.clone());
        Ok(leido)
    }

    fn un_fichero(self: &Rc<Self>, fichero: &Cambiado) -> gtk::Box {
        let abierto = self.abiertos.borrow().as_ref().is_some_and(|abiertos| abiertos.contains(&fichero.ruta));
        let flecha = etiqueta("", &["apagado"]);
        let nombre = parrafo(&glib::markup_escape_text(&fichero.nombre), &["mono"]);
        nombre.set_hexpand(true);
        let cuantas = match (fichero.mas, fichero.menos) {
            (Some(mas), Some(menos)) => parrafo(&cuentas(mas, menos), &["chico", "negrita"]),
            _ => parrafo(&t("binario"), &["menor", "negrita"]),
        };
        cuantas.set_wrap(false);
        let cuerpo = columna(0, &[]);
        cuerpo.add_css_class("diff");
        let dentro = fila(10, &[flecha.upcast_ref(), nombre.upcast_ref(), cuantas.upcast_ref()]);
        let (suyo, ruta) = (Rc::downgrade(self), fichero.ruta.clone());
        let mostrar = {
            let (cuerpo, flecha) = (cuerpo.clone(), flecha.clone());
            move |abierto: bool| {
                flecha.set_text(if abierto { "▾" } else { "▸" });
                cuerpo.set_visible(abierto);
                if let Some(suyo) = suyo.upgrade().filter(|_| abierto && cuerpo.first_child().is_none()) {
                    suyo.llenar(&cuerpo, &ruta);
                }
            }
        };
        mostrar(abierto);
        let (suyo, ruta) = (Rc::downgrade(self), fichero.ruta.clone());
        let boton = boton_con(&dentro, &["de-cambio"], || {});
        boton.set_widget_name(&format!("cambio-{}", fichero.ruta));
        boton.update_state(&[gtk::accessible::State::Expanded(Some(abierto))]);
        boton.connect_clicked(move |boton| {
            let Some(suyo) = suyo.upgrade() else { return };
            let abierto = {
                let mut abiertos = suyo.abiertos.borrow_mut();
                let abiertos = abiertos.get_or_insert_default();
                abiertos.insert(ruta.clone()) || !abiertos.remove(&ruta)
            };
            boton.update_state(&[gtk::accessible::State::Expanded(Some(abierto))]);
            mostrar(abierto);
        });
        let todo = columna(0, &[boton.upcast_ref(), cuerpo.upcast_ref()]);
        todo.add_css_class("cambio");
        todo.set_overflow(gtk::Overflow::Hidden);
        todo.set_widget_name(&fichero.ruta);
        todo
    }

    fn llenar(self: &Rc<Self>, cuerpo: &gtk::Box, ruta: &str) {
        let Some(datos) = self.datos.borrow().clone() else { return };
        let clave = [datos.base.clone().unwrap_or_default(), datos.punta.clone().unwrap_or_default(), ruta.to_string()];
        if let Some(leido) = self.leidos.borrow().get(&clave) {
            return self.poner_lineas(cuerpo, leido);
        }
        cuerpo.append(&nota(&t("Leyendo…"), "apagado"));
        let (suyo, cuerpo, ruta) = (self.clone(), cuerpo.clone(), ruta.to_string());
        glib::spawn_future_local(async move {
            let leido = suyo.leer(&datos, &ruta).await;
            vaciar(&cuerpo);
            match leido {
                Ok(leido) => suyo.poner_lineas(&cuerpo, &leido),
                Err(fallo) => cuerpo.append(&nota(&fallo.to_string(), "coral")),
            }
        });
    }

    fn poner_lineas(self: &Rc<Self>, cuerpo: &gtk::Box, leido: &Diferencias) {
        leido.notas.iter().for_each(|texto| cuerpo.append(&nota(texto, "secundario")));
        if !leido.trozos.is_empty() {
            let vista = las_lineas(leido);
            let suyo = Rc::downgrade(self);
            vista.buffer().connect_has_selection_notify(move |letras| {
                let Some(suyo) = suyo.upgrade().filter(|_| letras.has_selection()) else { return };
                let antes = suyo.seleccionado.upgrade().filter(|antes| antes != letras);
                suyo.seleccionado.set(Some(letras));
                if let Some(antes) = antes {
                    antes.place_cursor(&antes.start_iter());
                }
            });
            cuerpo.append(&vista);
        }
        if leido.recortado {
            cuerpo.append(&nota(&t("Es demasiado largo para enseñarlo entero: aquí falta una parte."), "secundario"));
        }
    }

    /// Copia lo seleccionado, si lo hay: el texto no coge el teclado, así que lo pide la ventana.
    pub fn copiar(&self) -> bool {
        let letras = self.seleccionado.upgrade().filter(|letras| letras.has_selection());
        letras.iter().for_each(|letras| letras.copy_clipboard(&self.nodo.clipboard()));
        letras.is_some()
    }
}

fn nota(texto: &str, clase: &str) -> gtk::Label {
    parrafo(&glib::markup_escape_text(texto), &["chico", "de-nota", clase])
}

/// Lo que va al margen de una línea: su tipo y sus números.
type AlMargen = (char, Option<u32>, Option<u32>);

/// Las líneas en orden: lo que va al margen y el texto. La cabecera de cada trozo es una más (`@`); la del primero, solo
/// si dice algo.
fn renglones(leido: &Diferencias) -> (Vec<AlMargen>, String) {
    let (mut margen, mut textos) = (Vec::new(), Vec::new());
    for (i, trozo) in leido.trozos.iter().enumerate() {
        if i > 0 || !trozo.cabecera.is_empty() {
            margen.push(('@', None, None));
            textos.push(format!("@@ {}", trozo.cabecera));
        }
        for (tipo, antes, ahora, texto) in &trozo.lineas {
            margen.push((*tipo, *antes, *ahora));
            textos.push(texto.clone());
        }
    }
    (margen, textos.join("\n"))
}

const HUECO: i32 = 2; // por encima y por debajo de cada línea

/// Un solo texto para todo el fichero, y no una etiqueta por línea. Los números y los signos se dibujan al margen: no
/// se copian al seleccionar el código.
fn las_lineas(leido: &Diferencias) -> gtk::TextView {
    let (margen, texto) = renglones(leido);
    let letras = gtk::TextBuffer::builder().text(texto).build();
    let fondo = |tono: &str| color(tono).with_alpha(0.13);
    let etiqueta = |nombre: &str, tono: &str| gtk::TextTag::builder().name(nombre).foreground(tono);
    for hecha in [
        etiqueta("+", TINTA).paragraph_background_rgba(&fondo(VERDE)).build(),
        etiqueta("-", TINTA).paragraph_background_rgba(&fondo(CORAL)).build(),
        etiqueta("@", TINTA_3).build(),
        etiqueta("\\", TINTA_3).style(pango::Style::Italic).build(),
    ] {
        letras.tag_table().add(&hecha);
    }
    let mut desde = letras.start_iter();
    for (tipo, ..) in &margen {
        let mut hasta = desde;
        hasta.forward_line();
        if *tipo != ' ' {
            letras.apply_tag_by_name(&tipo.to_string(), &desde, &hasta);
        }
        desde = hasta;
    }
    let vista = gtk::TextView::builder()
        .buffer(&letras)
        .editable(false)
        .cursor_visible(false)
        .focusable(false) // con el teclado puesto, la ventana se iría a buscar su principio
        .wrap_mode(gtk::WrapMode::WordChar)
        .pixels_above_lines(HUECO)
        .pixels_below_lines(HUECO)
        .css_classes(["lineas", "mono"])
        .build();
    let ancho_de = |texto: &str| vista.create_pango_layout(Some(texto)).pixel_size().0;
    let mayor = margen.iter().flat_map(|(_, antes, ahora)| [*antes, *ahora]).flatten().max().unwrap_or_default();
    let (de_numero, de_signo) = (ancho_de(&mayor.to_string()).max(ancho_de("000")) + 14, ancho_de("0") + 16);
    let (suya, pedido) = (vista.downgrade(), Cell::new((0, 0)));
    let al_margen = Lienzo::nuevo(2 * de_numero + de_signo, 0, move |_, foto, ancho, _| {
        let Some(vista) = suya.upgrade() else { return };
        // Se mide antes de saber su ancho; si el alto bueno llega mientras se reparte el sitio, GTK no lo vuelve a pedir y
        // queda un hueco debajo. Una vez por alto: si se le da otro a propósito, no se insiste.
        let (tiene, necesita) = (vista.height(), vista.measure(gtk::Orientation::Vertical, -1).1);
        if tiene != necesita && pedido.replace((tiene, necesita)) != (tiene, necesita) {
            let vista = vista.clone();
            glib::idle_add_local_once(move || vista.queue_resize());
        }
        let mut linea = vista.buffer().start_iter();
        for (tipo, antes, ahora) in &margen {
            let (arriba, alto) = vista.line_yrange(&linea);
            linea.forward_line();
            let (signo, tono) = match tipo {
                '+' => ("+", VERDE),
                '-' => ("−", CORAL),
                _ => ("", TINTA_2),
            };
            if !signo.is_empty() {
                foto.append_color(&color(tono).with_alpha(0.13), &graphene::Rect::new(0.0, arriba as f32, ancho, alto as f32));
            }
            let poner = |texto: &str, tono: &str, hasta: i32| {
                let letra = vista.create_pango_layout(Some(texto));
                foto.save();
                foto.translate(&graphene::Point::new((hasta - letra.pixel_size().0) as f32, (arriba + HUECO) as f32));
                foto.append_layout(&letra, &color(tono));
                foto.restore();
            };
            for (numero, hasta) in [(antes, de_numero), (ahora, 2 * de_numero)] {
                if let Some(numero) = numero {
                    poner(&numero.to_string(), TINTA_3, hasta);
                }
            }
            if !signo.is_empty() {
                poner(signo, tono, 2 * de_numero + de_signo - 8);
            }
        }
    });
    vista.set_gutter(gtk::TextWindowType::Left, Some(&al_margen));
    vista
}

#[cfg(test)]
mod pruebas {
    use super::*;
    use crate::datos::Trozo;

    fn cambios() -> Cambios {
        let fichero = |ruta: &str, mas, menos| Cambiado { ruta: ruta.into(), nombre: ruta.into(), mas, menos };
        Cambios {
            rama: Some("worktree-auto-x".into()),
            base: Some("1a2b3c4d5e6f".into()),
            punta: Some("99".into()),
            commits: 1,
            posteriores: 0,
            sin_commit: Some(0),
            ficheros: vec![fichero("a", Some(12), Some(3)), fichero("b.png", None, None)],
            aviso: None,
            aprobar: None,
        }
    }

    #[test]
    fn el_resumen_dice_la_rama_y_cuanto_cambia() {
        assert_eq!(resumen(&cambios()), "worktree-auto-x, desde 1a2b3c4d · 1 commit · 2 ficheros (+12 −3)");
        assert_eq!(
            resumen(&Cambios { rama: None, commits: 2, ficheros: vec![], ..cambios() }),
            "Desde 1a2b3c4d · 2 commits · 0 ficheros (+0 −0)"
        );
        assert_eq!(resumen(&Cambios { base: None, ..cambios() }), "worktree-auto-x");
    }

    #[test]
    fn se_dice_lo_que_no_sale() {
        assert!(notas(&cambios()).is_empty());
        let nada = Cambios { commits: 0, ficheros: vec![], sin_commit: Some(4), ..cambios() };
        assert_eq!(
            notas(&nada),
            ["El agente no dejó ningún commit en su rama.", "Ficheros que dejó sin commit en su worktree: 4. Aquí no salen."]
        );
        assert_eq!(notas(&Cambios { ficheros: vec![], ..cambios() }), ["Sus commits no cambian ningún fichero."]);
        assert!(notas(&Cambios { posteriores: 2, ..cambios() })[0].contains("después de su sesión: 2"));
        // Si no se pudo comparar, no se afirma que no dejó commits.
        assert_eq!(notas(&Cambios { aviso: Some("Por esto".into()), commits: 0, ..cambios() }), ["Por esto"]);
    }

    #[test]
    fn cada_linea_lleva_al_margen_lo_suyo() {
        let trozo = |cabecera: &str| Trozo {
            cabecera: cabecera.into(),
            lineas: vec![('-', Some(3), None, "uno".into()), ('+', None, Some(3), String::new())],
        };
        let leido = |trozos| Diferencias { trozos, notas: vec![], recortado: false };
        let suyas = [('-', Some(3), None), ('+', None, Some(3))];
        assert_eq!(renglones(&leido(vec![trozo("")])), (suyas.to_vec(), "uno\n".into()));
        let (margen, texto) = renglones(&leido(vec![trozo("def a():"), trozo("")]));
        assert_eq!(texto, "@@ def a():\nuno\n\n@@ \nuno\n");
        assert_eq!(margen.iter().map(|(tipo, ..)| *tipo).collect::<String>(), "@-+@-+");
    }
}
