//! La ventana de un registro cuando su consulta no contesta, en la ventana entera y contra un ManAgents de mentira.

use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use adw::prelude::*;
use escritorio::encuentro::Opciones;
use escritorio::http::Cliente;
use escritorio::ventana::{montar, Accion};
use gtk::glib;
use serde_json::{json, Value};

const NO_RESPONDE: &str = "ManAgents no responde.";
const LO_ULTIMO: &str = "Esto es lo último que se supo. ManAgents no responde.";

#[derive(Clone, Copy, PartialEq)]
enum Registro {
    Bien,
    /// Espera a que se cambie, y entonces contesta «tarde».
    Nunca,
    Corta,
}

struct Estado {
    registro: Registro,
    /// Las consultas de servicios y las de registros que han llegado, y de estas las que aún esperan.
    servicios: usize,
    registros: usize,
    a_medias: usize,
}

struct DeMentira(Mutex<Estado>, Condvar);

impl DeMentira {
    fn arrancar() -> (Arc<DeMentira>, Arc<Cliente>) {
        let estado = Estado { registro: Registro::Bien, servicios: 0, registros: 0, a_medias: 0 };
        let suyo = Arc::new(DeMentira(Mutex::new(estado), Condvar::new()));
        let oyente = TcpListener::bind("127.0.0.1:0").unwrap();
        let cliente = Arc::new(Cliente::nuevo(oyente.local_addr().unwrap().port(), "x"));
        let servidor = suyo.clone();
        std::thread::spawn(move || {
            for enchufe in oyente.incoming().flatten() {
                let servidor = servidor.clone();
                std::thread::spawn(move || servidor.atender(enchufe));
            }
        });
        (suyo, cliente)
    }

    fn atender(&self, mut enchufe: TcpStream) {
        let mut linea = String::new();
        let mut lector = BufReader::new(enchufe.try_clone().unwrap());
        let _ = lector.read_line(&mut linea);
        let entera = linea.split(' ').nth(1).unwrap_or_default().to_string();
        while lector.read_line(&mut linea).is_ok_and(|leido| leido > 2) {}
        let (ruta, consulta) = entera.split_once('?').unwrap_or((&entera, ""));
        let valor = |clave: &str| consulta.split('&').find_map(|uno| uno.strip_prefix(clave)?.strip_prefix('=')).unwrap_or("");
        let datos = match ruta {
            "/api/terminales/flujo" => {
                let _ = enchufe.write_all(b"HTTP/1.0 200 OK\r\n\r\n");
                return std::thread::sleep(Duration::from_secs(600));
            }
            "/api/proyectos" => {
                let uno = |nombre| json!({ "nombre": nombre, "resumen": "", "estado": "", "existe": true, "tiene_ficha": true, "tareas_abiertas": 0, "sesiones": 0, "planetas": 0 });
                json!({ "proyectos": [uno("Faro"), uno("Marea")], "aviso_contexto": 1, "carpeta": "/x" })
            }
            "/api/proyecto" => json!({
                "nombre": valor("nombre"), "resumen": "", "estado": "", "ruta": "/x", "existe": true, "tiene_ficha": true, "servicios": 2,
                "sesiones": [], "planetas": [], "tareas": [], "archivadas": 0, "ficha": "", "bitacora": [], "arranque": null,
                "seguir_por": null, "actualizada": null, "notas": null, "herramientas": [], "herramienta": "claude-code",
            }),
            "/api/servicios" => {
                self.0.lock().unwrap().servicios += 1;
                let uno = |id| json!({ "id": id, "tipo": "compose", "nombre": id, "puerto": null, "estado": "en_marcha", "detalle": "", "contenedores": [] });
                json!({ "servicios": [uno("web"), uno("datos")] })
            }
            "/api/agentes" => json!({ "agentes": [], "fallos": [], "tope": 30, "modelos": [] }),
            "/api/registro" => match self.registro(valor("servicio")) {
                Some(texto) => json!({ "registro": texto }),
                None => return,
            },
            _ => json!({ "proyectos": {} }),
        };
        responder(&mut enchufe, &datos);
    }

    fn registro(&self, servicio: &str) -> Option<String> {
        let mut estado = self.0.lock().unwrap();
        estado.registros += 1;
        match estado.registro {
            Registro::Bien => Some(format!("lo que dice {servicio}")),
            Registro::Corta => None,
            Registro::Nunca => {
                estado.a_medias += 1;
                estado = self.1.wait_while(estado, |estado| estado.registro == Registro::Nunca).unwrap();
                estado.a_medias -= 1;
                Some(format!("tarde, {servicio}"))
            }
        }
    }

    fn poner(&self, registro: Registro) {
        self.0.lock().unwrap().registro = registro;
        self.1.notify_all();
    }

    fn servicios(&self) -> usize {
        self.0.lock().unwrap().servicios
    }

    fn registros(&self) -> usize {
        self.0.lock().unwrap().registros
    }

    fn a_medias(&self) -> usize {
        self.0.lock().unwrap().a_medias
    }
}

fn responder(enchufe: &mut TcpStream, datos: &Value) {
    let cuerpo = datos.to_string();
    let _ = enchufe.write_all(format!("HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{cuerpo}", cuerpo.len()).as_bytes());
}

/// Deja que la ventana siga a lo suyo hasta que valga, o ese tiempo.
fn esperar(segundos: u64, vale: impl Fn() -> bool) -> bool {
    let limite = Instant::now() + Duration::from_secs(segundos);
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

/// Lo que se lee en ese y en todo lo que lleva dentro.
fn textos(de: &gtk::Widget) -> String {
    if !de.is_visible() {
        return String::new();
    }
    let suyo = de.downcast_ref::<gtk::Label>().map(|uno| uno.text().to_string() + "\n").unwrap_or_default();
    let hijos = std::iter::successors(de.first_child(), |hijo| hijo.next_sibling());
    suyo + &hijos.map(|hijo| textos(&hijo)).collect::<String>()
}

/// Necesita pantalla: `cargo test -- --ignored`, dentro de una sesión gráfica. Tarda cerca de un minuto: los topes son los de
/// verdad.
#[test]
#[ignore]
fn un_registro_que_no_contesta_se_dice_y_no_para_lo_demas() {
    // Antes de que GTK lo lea: lo que recuerda la ventana no es de quien prueba.
    let carpeta = std::env::temp_dir().join(format!("registro-sin-respuesta-{}", std::process::id()));
    std::env::set_var("XDG_DATA_HOME", &carpeta);
    adw::init().unwrap();
    let (servidor, cliente) = DeMentira::arrancar();
    let ventana = adw::ApplicationWindow::builder().default_width(1200).default_height(800).build();
    ventana.present();
    let hacer = montar(&ventana, cliente, Opciones { demo: true }, false);
    let dice = || ventana.visible_dialog().map(|dialogo| textos(dialogo.upcast_ref())).unwrap_or_default();
    let leer = |servicio: &str| {
        assert!(esperar(10, || ventana.visible_dialog().is_none()), "la de antes no se cierra");
        hacer(Accion::LeerServicio(servicio.into()));
        assert!(ventana.visible_dialog().is_some(), "no se abre");
    };
    let cerrar = || ventana.visible_dialog().unwrap().close();
    assert!(esperar(10, || textos(ventana.upcast_ref()).contains("datos")), "no se ven los servicios");

    // Colgada desde el principio: los servicios se siguen mirando, y se dice al pasar su tope.
    servidor.poner(Registro::Nunca);
    leer("web");
    let abierta = Instant::now();
    assert!(esperar(5, || servidor.a_medias() == 1), "no pregunta por el registro");
    let antes = servidor.servicios();
    assert!(esperar(12, || servidor.servicios() >= antes + 3), "los servicios ya no se miran");
    assert_eq!(servidor.registros(), 1, "no espera a la que está en marcha para hacer otra");
    assert!(dice().contains("Leyendo…"), "{}", dice());
    assert!(esperar(15, || dice().contains(NO_RESPONDE)), "no dice que no contesta: {}", dice());
    assert!(abierta.elapsed() >= Duration::from_secs(19), "se cansa antes de tiempo");
    assert!(!dice().contains("Leyendo…") && !dice().contains(LO_ULTIMO), "{}", dice());

    // Se recupera sola.
    servidor.poner(Registro::Bien);
    assert!(esperar(10, || dice().contains("lo que dice web")), "no se recupera: {}", dice());
    assert!(!dice().contains(NO_RESPONDE), "{}", dice());

    // Con algo ya leído, se dice al tercer fallo seguido y sin quitarlo.
    let antes = servidor.registros();
    servidor.poner(Registro::Corta);
    assert!(esperar(20, || dice().contains(LO_ULTIMO)), "no dice que ha dejado de contestar: {}", dice());
    assert_eq!(servidor.registros() - antes, 3, "a los tres seguidos");
    assert!(dice().contains("lo que dice web"), "ha quitado lo que se leía: {}", dice());
    servidor.poner(Registro::Bien);
    assert!(esperar(10, || !dice().contains(NO_RESPONDE)), "lo sigue diciendo: {}", dice());

    // Cerrada con la consulta a medias, se abre otra: lo que llega tarde no se pinta en ella.
    servidor.poner(Registro::Nunca);
    assert!(esperar(10, || servidor.a_medias() == 1));
    cerrar();
    let antes = servidor.servicios();
    assert!(esperar(20, || servidor.servicios() >= antes + 2), "cerrada, los servicios ya no se miran");
    leer("datos");
    assert!(esperar(5, || servidor.a_medias() >= 1));
    servidor.poner(Registro::Bien);
    assert!(esperar(10, || dice().contains("datos\n")), "{}", dice());
    assert!(!esperar(3, || dice().contains("web")), "pinta lo de la otra: {}", dice());

    // Al pasar a otro proyecto se va con el suyo.
    servidor.poner(Registro::Nunca);
    assert!(esperar(10, || servidor.a_medias() == 1));
    hacer(Accion::VerProyecto("Marea".into()));
    assert!(esperar(10, || ventana.visible_dialog().is_none()), "sigue abierta en otro proyecto");
    let (servicios, registros) = (servidor.servicios(), servidor.registros());
    assert!(esperar(20, || servidor.servicios() >= servicios + 2), "no se miran los servicios del otro");
    assert_eq!(servidor.registros(), registros, "sigue preguntando por el de antes");

    servidor.poner(Registro::Bien);
    ventana.destroy();
    let _ = std::fs::remove_dir_all(&carpeta);
}
