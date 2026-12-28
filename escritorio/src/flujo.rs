//! El flujo de las terminales: un hilo que lo lee, entiende cada suceso y lo pasa a la ventana. Si se corta, vuelve a
//! pedirlo; el servidor empieza cada vez con una foto de lo que hay, así que no hay nada que recuperar a mano.

use std::io::BufRead;
use std::sync::Arc;
use std::time::Duration;

use gtk::glib;
use serde::Deserialize;
use serde_json::Value;

use crate::datos::Terminal;
use crate::http::{Cliente, Fallo};

/// Esperas entre intentos de recuperarlo, las mismas que en la web.
pub const REINTENTOS: [Duration; 3] = [Duration::from_secs(1), Duration::from_secs(2), Duration::from_secs(5)];

#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum Suceso {
    Alta {
        terminal: Terminal,
    },
    Salida {
        id: String,
        #[serde(rename = "d", deserialize_with = "de_base64")]
        bytes: Vec<u8>,
    },
    Vivo {
        id: String,
        vivo: Value,
    },
    /// La persona le ha puesto nombre, o la conversación es otra (`/clear`, `/new`).
    Titulo {
        id: String,
        titulo: String,
    },
    Fin {
        id: String,
        codigo: Option<i32>,
    },
    Baja {
        id: String,
    },
    /// Ya ha llegado entera la foto con la que empieza el flujo.
    AlDia,
    /// El latido, o algo que esta versión no conoce.
    #[serde(other)]
    Otro,
}

fn de_base64<'de, D: serde::Deserializer<'de>>(leido: D) -> Result<Vec<u8>, D::Error> {
    String::deserialize(leido).map(|texto| glib::base64_decode(&texto))
}

#[derive(Debug, Clone, PartialEq)]
pub enum Aviso {
    /// Empieza una foto nueva: lo que no salga en ella hasta `AlDia` ya no está.
    Conectado,
    Suceso(Suceso),
    Desconectado,
    /// La llave ya no vale: hay otro ManAgents en ese puerto y todavía no se sabe la suya. Se dice una vez.
    SinLlave,
    /// El que hay ahora en marcha es de una versión que no se entiende con esta. Lo dice quien busca (`buscar`).
    OtraVersion(String),
}

/// Lee el flujo en su propio hilo hasta que `avisar` devuelva `false` (la ventana ya no está). Antes de cada intento, `buscar`
/// mira si hay otro ManAgents y, si lo hay, cambia el cliente a él.
pub fn seguir(
    cliente: Arc<Cliente>,
    reintentos: &'static [Duration],
    buscar: impl Fn(&Cliente) -> bool + Send + 'static,
    avisar: impl Fn(Aviso) -> bool + Send + 'static,
) {
    std::thread::Builder::new()
        .name("flujo".into())
        .spawn(move || {
            let (mut fallos, mut dicho) = (0, false);
            loop {
                match cliente.flujo() {
                    Err(Fallo::SinLlave) => {
                        if buscar(&cliente) {
                            continue;
                        }
                        if !dicho && !avisar(Aviso::SinLlave) {
                            return;
                        }
                        dicho = true;
                    }
                    Err(_) => {}
                    Ok(lector) => {
                        (fallos, dicho) = (0, false);
                        if !avisar(Aviso::Conectado) {
                            return;
                        }
                        for linea in lector.lines() {
                            let Ok(linea) = linea else { break };
                            // Una línea cortada a medias acaba aquí: el flujo ya no sigue y llegará otra foto.
                            let Ok(suceso) = serde_json::from_str(&linea) else { break };
                            // El latido también: con las terminales calladas es lo único que dice si la ventana sigue.
                            if !avisar(Aviso::Suceso(suceso)) {
                                return;
                            }
                        }
                        if !avisar(Aviso::Desconectado) {
                            return;
                        }
                    }
                }
                std::thread::sleep(reintentos[fallos.min(reintentos.len() - 1)]);
                fallos += 1;
                if buscar(&cliente) {
                    fallos = 0;
                }
            }
        })
        .expect("no se pudo crear el hilo del flujo");
}

#[cfg(test)]
mod pruebas {
    use std::io::{Read, Write};

    use super::*;

    #[test]
    fn entiende_los_sucesos_y_pasa_por_alto_los_que_no_conoce() {
        let leer = |texto: &str| serde_json::from_str::<Suceso>(texto).unwrap();
        assert_eq!(
            leer(r#"{"t": "salida", "id": "x", "d": "w6EbWw=="}"#),
            Suceso::Salida { id: "x".into(), bytes: "á\x1b[".into() }
        );
        assert_eq!(leer(r#"{"t": "fin", "id": "x", "codigo": -9}"#), Suceso::Fin { id: "x".into(), codigo: Some(-9) });
        assert_eq!(
            leer(r#"{"t": "titulo", "id": "x", "titulo": "Portada"}"#),
            Suceso::Titulo { id: "x".into(), titulo: "Portada".into() }
        );
        assert_eq!(leer(r#"{"t": "al_dia"}"#), Suceso::AlDia);
        assert_eq!(leer(r#"{"t": "de_otra_version", "id": 3}"#), Suceso::Otro);
    }

    #[test]
    fn el_hilo_acaba_aunque_solo_lleguen_latidos_cuando_ya_no_hay_ventana() {
        let oyente = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let cliente = Arc::new(Cliente::nuevo(oyente.local_addr().unwrap().port(), "x"));
        std::thread::spawn(move || {
            let (mut enchufe, _) = oyente.accept().unwrap();
            let _ = enchufe.read(&mut [0; 1024]);
            let _ = enchufe.write_all(b"HTTP/1.0 200 OK\r\n\r\n{\"t\": \"al_dia\"}\n");
            while enchufe.write_all(b"{\"t\": \"latido\"}\n").is_ok() {
                std::thread::sleep(Duration::from_millis(20));
            }
        });
        // El hilo es el dueño de `enviar`: el canal se cierra cuando acaba.
        let (enviar, recibir) = std::sync::mpsc::channel();
        seguir(
            cliente,
            &REINTENTOS,
            |_| false,
            move |aviso| {
                let sigue = matches!(aviso, Aviso::Conectado | Aviso::Suceso(Suceso::AlDia));
                enviar.send(aviso).unwrap();
                sigue
            },
        );
        let espera = Duration::from_secs(5);
        assert_eq!(recibir.recv_timeout(espera), Ok(Aviso::Conectado));
        assert_eq!(recibir.recv_timeout(espera), Ok(Aviso::Suceso(Suceso::AlDia)));
        assert_eq!(recibir.recv_timeout(espera), Ok(Aviso::Suceso(Suceso::Otro)));
        assert_eq!(recibir.recv_timeout(espera), Err(std::sync::mpsc::RecvTimeoutError::Disconnected));
    }
}
