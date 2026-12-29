//! Las ventanas que se abren encima: un título, un cuerpo que se desplaza si no cabe y un pie que queda a la vista.

use adw::prelude::*;
use gtk::glib;
use gtk::subclass::prelude::ObjectSubclassIsExt;

use crate::idioma::t;
use crate::piezas::{boton, boton_con, columna, etiqueta, fila, icono, parrafo, trazos, vaciar};
use crate::ventana::{Accion, Acciones};

#[derive(Clone)]
pub struct Dialogo {
    pub nodo: adw::Dialog,
    pub titulo: gtk::Label,
    /// Entre el título y el cuerpo, para lo que no se desplaza.
    pub nav: gtk::Box,
    pub desplaza: gtk::ScrolledWindow,
    pub cuerpo: gtk::Box,
    pub pie: gtk::Box,
}

impl Dialogo {
    pub fn nuevo(titulo: &str, ancho: i32) -> Dialogo {
        Dialogo::de_alto(titulo, ancho, 0)
    }

    /// Una que no baja de ese alto, si cabe: lo que enseña cambia, y si no iría dando saltos.
    pub fn de_alto(titulo: &str, ancho: i32, alto: i32) -> Dialogo {
        let encabeza = parrafo(&glib::markup_escape_text(titulo), &["h3", "titulo-de-dialogo"]);
        let (cuerpo, pie) = (columna(0, &[]), columna(12, &[]));
        cuerpo.add_css_class("cuerpo-de-dialogo");
        pie.add_css_class("pie-de-dialogo");
        let desplaza = gtk::ScrolledWindow::builder()
            .child(&cuerpo)
            .hscrollbar_policy(gtk::PolicyType::Never)
            .propagate_natural_height(true)
            .vexpand(true)
            .build();
        let nav = fila(8, &[]);
        nav.add_css_class("nav-de-dialogo");
        nav.set_visible(false);
        let todo = columna(0, &[encabeza.upcast_ref(), nav.upcast_ref(), desplaza.upcast_ref(), pie.upcast_ref()]);
        // Crece con lo que lleva dentro: si no, el motivo de un fallo quedaría debajo del pie, sin verse.
        let nodo = adw::Dialog::builder().title(titulo).follows_content_size(true).child(&de_ancho(&todo, ancho, alto)).build();
        Dialogo { nodo, titulo: encabeza, nav, desplaza, cuerpo, pie }
    }

    /// Quita lo que hay en el cuerpo para poner otra cosa. Antes suelta el teclado: si lo tenía un botón que se va, la
    /// ventana lo sigue teniendo por suyo y lo siguiente que lo pide no lo coge.
    pub fn vaciar(&self) {
        if let Some(raiz) = self.nodo.root() {
            raiz.set_focus(None::<&gtk::Widget>);
        }
        vaciar(&self.cuerpo);
    }

    /// Los botones del pie, a la derecha.
    pub fn botones(&self, botones: &[&gtk::Button]) {
        vaciar(&self.pie);
        let suyos = fila(8, &[]);
        suyos.set_halign(gtk::Align::End);
        botones.iter().for_each(|boton| suyos.append(*boton));
        self.pie.append(&suyos);
    }

    pub fn boton_de_cerrar(&self, texto: &str) -> gtk::Button {
        let suyo = self.nodo.downgrade();
        boton(None, texto, &["boton"], move || {
            if let Some(dialogo) = suyo.upgrade() {
                dialogo.close();
            }
        })
    }
}

/// Pide un ancho, pero se conforma con menos si la ventana es más estrecha. El alto, el que haga falta con el ancho que toque.
mod de_ancho {
    use std::cell::Cell;

    use gtk::glib;
    use gtk::prelude::*;
    use gtk::subclass::prelude::*;

    #[derive(Default)]
    pub struct DeAncho {
        pub ancho: Cell<i32>,
        pub alto: Cell<i32>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for DeAncho {
        const NAME: &'static str = "ManAgentsDeAncho";
        type Type = super::DeAncho;
        type ParentType = gtk::LayoutManager;
    }

    impl ObjectImpl for DeAncho {}

    impl LayoutManagerImpl for DeAncho {
        fn request_mode(&self, _: &gtk::Widget) -> gtk::SizeRequestMode {
            gtk::SizeRequestMode::HeightForWidth
        }

        fn measure(&self, de: &gtk::Widget, sentido: gtk::Orientation, para: i32) -> (i32, i32, i32, i32) {
            let Some(dentro) = de.first_child() else { return (0, 0, -1, -1) };
            let ancho = self.ancho.get();
            if sentido == gtk::Orientation::Horizontal {
                let minimo = dentro.measure(sentido, -1).0;
                return (minimo, minimo.max(ancho), -1, -1);
            }
            let (minimo, natural, ..) = dentro.measure(sentido, if para < 0 { ancho } else { para });
            (minimo, natural.max(self.alto.get()), -1, -1)
        }

        fn allocate(&self, de: &gtk::Widget, ancho: i32, alto: i32, base: i32) {
            if let Some(dentro) = de.first_child() {
                dentro.allocate(ancho, alto, base, None);
            }
        }
    }
}

glib::wrapper! {
    pub struct DeAncho(ObjectSubclass<de_ancho::DeAncho>) @extends gtk::LayoutManager;
}

fn de_ancho(dentro: &gtk::Box, ancho: i32, alto: i32) -> gtk::Box {
    let (hecho, reparto) = (columna(0, &[dentro.upcast_ref()]), glib::Object::new::<DeAncho>());
    reparto.imp().ancho.set(ancho);
    reparto.imp().alto.set(alto);
    hecho.set_layout_manager(Some(reparto));
    hecho
}

/// Un campo de una línea con su rótulo encima.
pub fn campo(rotulo: &gtk::Label, tope: i32) -> (gtk::Box, gtk::Entry) {
    let campo = gtk::Entry::builder().max_length(tope).activates_default(true).css_classes(["campo"]).build();
    rotulo.set_mnemonic_widget(Some(&campo));
    (columna(6, &[rotulo.upcast_ref(), campo.upcast_ref()]), campo)
}

/// Dónde se dice por qué no se ha podido.
pub fn hueco_de_error() -> gtk::Label {
    let hecho = parrafo("", &["texto", "coral"]);
    hecho.set_visible(false);
    hecho
}

pub fn decir(hueco: &gtk::Label, motivo: Option<&str>) {
    hueco.set_text(motivo.unwrap_or_default());
    hueco.set_visible(motivo.is_some());
}

/// Una orden de la terminal, para seleccionarla o copiarla entera.
pub fn orden(texto: &str, acciones: &Acciones) -> gtk::Box {
    let letra = etiqueta(texto, &["mono", "orden"]);
    letra.set_wrap(true);
    letra.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    letra.set_selectable(true);
    let hecha = fila(6, &[letra.upcast_ref(), copiar(texto, acciones).upcast_ref()]);
    hecha.set_halign(gtk::Align::Start);
    hecha
}

pub fn copiar(texto: &str, acciones: &Acciones) -> gtk::Button {
    let (suyas, suyo) = (acciones.clone(), texto.to_string());
    let dentro = fila(4, &[icono(trazos::COPIAR, 12).upcast_ref(), etiqueta(&t("Copiar"), &[]).upcast_ref()]);
    boton_con(&dentro, &["boton", "de-copiar"], move || suyas(Accion::Copiar(suyo.clone())))
}

/// Abrir una de estas ventanas, cerrarla de cada manera y mirar qué queda de ella.
#[cfg(test)]
pub(crate) mod pruebas {
    use std::cell::Cell;
    use std::io::{Read, Write};
    use std::rc::Rc;
    use std::sync::{mpsc, Arc};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::http::Cliente;

    #[derive(Clone, Copy, Debug, PartialEq)]
    pub enum Cierre {
        /// Sin tocar nada.
        Cancelar,
        Escape,
        /// Con todo escrito.
        CancelarEscrita,
        EscapeEscrita,
        /// Se manda y el servidor contesta que sí, que no (y se cancela) o nada.
        Bien,
        Mal,
        SinNadie,
        /// Se cierra con la petición en marcha y después contesta.
        AntesDeBien,
        AntesDeMal,
        AntesDeSinNadie,
    }

    impl Cierre {
        pub const TODOS: [Cierre; 10] = [
            Cierre::Cancelar,
            Cierre::Escape,
            Cierre::CancelarEscrita,
            Cierre::EscapeEscrita,
            Cierre::Bien,
            Cierre::Mal,
            Cierre::SinNadie,
            Cierre::AntesDeBien,
            Cierre::AntesDeMal,
            Cierre::AntesDeSinNadie,
        ];
    }

    pub fn esperar(vale: impl Fn() -> bool) -> bool {
        let limite = Instant::now() + Duration::from_secs(3);
        while !vale() {
            if Instant::now() > limite {
                return false;
            }
            if !glib::MainContext::default().iteration(false) {
                std::thread::sleep(Duration::from_millis(1));
            }
        }
        true
    }

    /// Ese y todo lo que lleva dentro.
    pub fn todos(de: &gtk::Widget) -> Vec<gtk::Widget> {
        let hijos = std::iter::successors(de.first_child(), |hijo| hijo.next_sibling());
        std::iter::once(de.clone()).chain(hijos.flat_map(|hijo| todos(&hijo))).collect()
    }

    pub fn pulsar(dialogo: &adw::Dialog, rotulos: &[&str]) {
        let dice = |de: &gtk::Widget| {
            todos(de).iter().filter_map(|uno| uno.downcast_ref::<gtk::Label>()).any(|uno| rotulos.contains(&uno.text().as_str()))
        };
        let boton = todos(dialogo.upcast_ref()).into_iter().find(|uno| uno.is::<gtk::Button>() && dice(uno));
        let boton = boton.unwrap_or_else(|| panic!("no está {rotulos:?}")).downcast::<gtk::Button>().unwrap();
        assert!(boton.is_sensitive(), "{rotulos:?} está apagado");
        boton.emit_clicked();
    }

    pub fn escribir(dialogo: &adw::Dialog, textos: &[&str]) {
        let campos = todos(dialogo.upcast_ref()).into_iter().filter_map(|uno| uno.downcast::<gtk::Entry>().ok());
        campos.zip(textos).for_each(|(campo, texto)| campo.set_text(texto));
    }

    /// Lo que hace la tecla: el atajo que libadwaita pone en la hoja en la que va lo de dentro.
    fn escape(dialogo: &adw::Dialog) {
        let hecho = todos(dialogo.upcast_ref()).into_iter().any(|uno| {
            let suyos: Vec<_> = uno.observe_controllers().iter::<glib::Object>().flatten().collect();
            let atajos = suyos.iter().filter_map(|suyo| suyo.downcast_ref::<gtk::ShortcutController>());
            let mut atajos = atajos.flat_map(|suyo| suyo.iter::<glib::Object>().flatten().collect::<Vec<_>>());
            let suyo = atajos.find_map(|atajo| {
                let atajo = atajo.downcast::<gtk::Shortcut>().ok()?;
                atajo.action().filter(|_| atajo.trigger().is_some_and(|tecla| tecla.to_str() == "Escape"))
            });
            suyo.is_some_and(|accion| accion.activate(gtk::ShortcutActionFlags::empty(), &uno, None))
        });
        assert!(hecho, "Escape no hace nada");
    }

    /// El estado y el cuerpo; sin ellos, corta.
    pub type Respuesta = Option<(u16, &'static str)>;

    /// Un servidor que atiende una petición: avisa de que ha llegado y contesta lo que se le diga, o corta.
    pub fn servidor() -> (Arc<Cliente>, mpsc::Receiver<()>, mpsc::Sender<Respuesta>) {
        let oyente = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let cliente = Arc::new(Cliente::nuevo(oyente.local_addr().unwrap().port(), "x"));
        let ((llega, llegada), (contesta, contestacion)) = (mpsc::channel(), mpsc::channel());
        std::thread::spawn(move || {
            let (mut enchufe, _) = oyente.accept().unwrap();
            let _ = enchufe.read(&mut [0; 4096]);
            let _ = llega.send(());
            if let Ok(Some((estado, cuerpo))) = contestacion.recv() {
                let cabeza = format!("HTTP/1.0 {estado} X\r\nContent-Length: {}\r\n\r\n", str::len(cuerpo));
                enchufe.write_all((cabeza + cuerpo).as_bytes()).unwrap();
            }
        });
        (cliente, llegada, contesta)
    }

    /// Lo que sigue vivo después de cerrarla así. `abrir` recibe el testigo que guarda su `hecho`, y suma uno al llamarlo;
    /// `rellenar` la deja a falta de pulsar su botón.
    pub fn lo_que_queda(
        como: Cierre,
        abrir: impl Fn(&adw::Window, Arc<Cliente>, Rc<Cell<u32>>),
        rellenar: impl Fn(&adw::Dialog),
    ) -> Vec<String> {
        adw::init().unwrap();
        let ventana = adw::Window::builder().default_width(900).default_height(700).content(&columna(0, &[])).build();
        ventana.present();
        let (cliente, llegada, contestar) = servidor();
        let (suyo, testigo) = (Arc::downgrade(&cliente), Rc::new(Cell::new(0)));
        abrir(&ventana, cliente, testigo.clone());
        let dialogo = ventana.visible_dialog().expect("no se abre");
        // Hasta que no se ve lo de dentro no está abierta del todo, y Escape aún no la cierra.
        let abierta = || todos(dialogo.upcast_ref()).iter().any(|uno| uno.is::<gtk::Button>() && uno.is_mapped());
        assert!(esperar(abierta), "no se ve");

        let mut vistos: Vec<glib::WeakRef<gtk::Widget>> = vec![];
        let mut apuntar = || {
            let ya: Vec<_> = vistos.iter().filter_map(|uno| uno.upgrade()).collect();
            vistos.extend(todos(dialogo.upcast_ref()).iter().filter(|uno| !ya.contains(uno)).map(|uno| uno.downgrade()));
        };
        apuntar();
        let cancelar = || pulsar(&dialogo, &["Cancelar", "Cerrar"]);
        if !matches!(como, Cierre::Cancelar | Cierre::Escape) {
            rellenar(&dialogo);
            apuntar();
        }
        match como {
            Cierre::Cancelar | Cierre::CancelarEscrita => cancelar(),
            Cierre::Escape | Cierre::EscapeEscrita => escape(&dialogo),
            _ => {
                let mandar = dialogo.default_widget().and_downcast::<gtk::Button>().unwrap();
                assert!(mandar.is_sensitive(), "no deja mandarlo");
                mandar.emit_clicked();
                assert!(esperar(|| llegada.try_recv().is_ok()), "no llega la petición");
            }
        }
        let respuesta = match como {
            Cierre::Bien | Cierre::AntesDeBien => Some((200, r#"{"proyecto": "Faro"}"#)),
            Cierre::Mal | Cierre::AntesDeMal => Some((400, r#"{"error": "No se puede."}"#)),
            _ => None,
        };
        let (sigue, a_la_vista) = (dialogo.downgrade(), || ventana.visible_dialog().is_some());
        match como {
            Cierre::Bien | Cierre::SinNadie => contestar.send(respuesta).unwrap(),
            Cierre::Mal => {
                contestar.send(respuesta).unwrap();
                let dicho = || {
                    let textos = todos(dialogo.upcast_ref()).into_iter().filter_map(|uno| uno.downcast::<gtk::Label>().ok());
                    textos.into_iter().any(|uno| uno.is_visible() && uno.text() == "No se puede.")
                };
                assert!(esperar(dicho), "no dice por qué");
                cancelar();
            }
            Cierre::AntesDeBien | Cierre::AntesDeMal | Cierre::AntesDeSinNadie => cancelar(),
            _ => {}
        }
        drop(dialogo);
        assert!(esperar(|| !a_la_vista()), "{como:?}: no se cierra");
        let mut quedan = vec![];
        if matches!(como, Cierre::AntesDeBien | Cierre::AntesDeMal | Cierre::AntesDeSinNadie) {
            if !esperar(|| sigue.upgrade().is_none()) {
                quedan.push("la ventana, con la petición en marcha".to_string());
            }
            assert_eq!(testigo.get(), 0, "{como:?}: dice que ha acabado sin haberlo hecho");
            contestar.send(respuesta).unwrap();
        }
        let avisa = matches!(como, Cierre::Bien | Cierre::SinNadie | Cierre::AntesDeBien | Cierre::AntesDeSinNadie);
        esperar(|| {
            vistos.iter().all(|uno| uno.upgrade().is_none()) && Rc::strong_count(&testigo) == 1 && suyo.strong_count() == 0
        });
        assert_eq!(testigo.get(), avisa as u32, "{como:?}: veces que avisa");
        assert!(!a_la_vista(), "{como:?}: ha vuelto a abrirse");
        quedan.extend(vistos.iter().filter_map(|uno| uno.upgrade()).map(|uno| uno.type_().name().to_string()));
        quedan.extend((Rc::strong_count(&testigo) > 1).then(|| "su `hecho`".to_string()));
        quedan.extend((suyo.strong_count() > 0).then(|| "el cliente".to_string()));
        ventana.destroy();
        quedan
    }

    /// Falla si queda algo, y dice qué en cada caso.
    pub fn no_queda_nada(abrir: impl Fn(&adw::Window, Arc<Cliente>, Rc<Cell<u32>>), rellenar: impl Fn(&adw::Dialog)) {
        let quedan = Cierre::TODOS.map(|como| (como, lo_que_queda(como, &abrir, &rellenar)));
        let quedan: Vec<_> = quedan.iter().filter(|(_, quedan)| !quedan.is_empty()).collect();
        assert!(quedan.is_empty(), "sigue vivo:\n{}", quedan.iter().map(|uno| format!("{uno:?}\n")).collect::<String>());
    }
}
