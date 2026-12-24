use crate::{Body, Error, Headers, header, read_head};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::thread;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug)]
pub struct Limits {
    pub connections: usize,
    pub body: usize,
    /// The whole request must arrive within this time, however slowly it trickles in.
    pub request: Duration,
    /// How long one write of the answer may take.
    pub write: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        Limits { connections: 64, body: 48 << 20, request: Duration::from_secs(30), write: Duration::from_secs(30) }
    }
}

pub struct Request {
    pub method: String,
    pub path: String,
    headers: Headers,
    pub body: Vec<u8>,
    pub from: SocketAddr,
}

impl Request {
    pub fn header(&self, name: &str) -> Option<&str> {
        header(&self.headers, name)
    }
}

/// Listens until it's dropped. Each connection gets a thread.
pub struct Server {
    address: SocketAddr,
    over: Arc<AtomicBool>,
}

impl Server {
    pub fn start(address: SocketAddr, limits: Limits, handler: impl Fn(Request, Responder) + Send + Sync + 'static) -> io::Result<Self> {
        let listener = TcpListener::bind(address)?;
        let server = Server { address: listener.local_addr()?, over: Arc::default() };
        let (over, handler, open) = (server.over.clone(), Arc::new(handler), Arc::new(AtomicUsize::new(0)));
        thread::Builder::new().name("http".into()).spawn(move || {
            for stream in listener.incoming() {
                if over.load(Ordering::SeqCst) {
                    return;
                }
                let Ok(stream) = stream else {
                    thread::sleep(Duration::from_millis(50)); // such as too many open files
                    continue;
                };
                let slot = Slot::take(&open);
                if slot.count > limits.connections {
                    let _ = Responder { stream }.send(503, "text/plain", b"busy");
                    continue;
                }
                let handler = handler.clone();
                let _ = thread::Builder::new().spawn(move || {
                    let _slot = slot;
                    serve(stream, limits, &*handler);
                });
            }
        })?;
        Ok(server)
    }

    pub fn address(&self) -> SocketAddr {
        self.address
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.over.store(true, Ordering::SeqCst);
        let _ = TcpStream::connect_timeout(&self.address, Duration::from_secs(1)); // wakes the listener
    }
}

/// Counts an open connection for as long as it lives.
struct Slot {
    open: Arc<AtomicUsize>,
    count: usize,
}

impl Slot {
    fn take(open: &Arc<AtomicUsize>) -> Self {
        Slot { open: open.clone(), count: open.fetch_add(1, Ordering::SeqCst) + 1 }
    }
}

impl Drop for Slot {
    fn drop(&mut self) {
        self.open.fetch_sub(1, Ordering::SeqCst);
    }
}

fn serve(stream: TcpStream, limits: Limits, handler: &dyn Fn(Request, Responder)) {
    let Ok(reading) = stream.try_clone() else { return };
    let _ = stream.set_nodelay(true);
    let _ = stream.set_write_timeout(Some(limits.write));
    let responder = Responder { stream };
    match read_request(reading, limits) {
        Ok(request) => handler(request, responder),
        Err(Error::Closed) => {}
        Err(e) => {
            let code = match e {
                Error::TooBig(_) => 413,
                Error::TimedOut => 408,
                _ => 400,
            };
            let _ = responder.send(code, "text/plain", e.to_string().as_bytes());
        }
    }
}

fn read_request(stream: TcpStream, limits: Limits) -> Result<Request, Error> {
    let from = stream.peer_addr()?;
    let mut reader = BufReader::new(Deadline { stream, end: Instant::now() + limits.request });
    let (first, headers) = read_head(&mut reader)?;
    let mut parts = first.split(' ');
    let (Some(method), Some(path), Some("HTTP/1.1" | "HTTP/1.0"), None) = (parts.next(), parts.next(), parts.next(), parts.next()) else {
        return Err(Error::Malformed("the request line"));
    };
    if !method.bytes().all(|b| b.is_ascii_uppercase()) || method.is_empty() || !path.starts_with('/') {
        return Err(Error::Malformed("the request line"));
    }
    if header(&headers, "expect").is_some_and(|v| v.eq_ignore_ascii_case("100-continue")) {
        (&reader.get_ref().stream).write_all(b"HTTP/1.1 100 Continue\r\n\r\n")?;
    }
    let (method, path) = (method.to_string(), path.to_string());
    let body = Body::new(reader, &headers, false)?.read_all(limits.body)?;
    Ok(Request { method, path, headers, body, from })
}

struct Deadline {
    stream: TcpStream,
    end: Instant,
}

impl Read for Deadline {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        let left = self.end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        self.stream.set_read_timeout(Some(left))?;
        self.stream.read(into)
    }
}

/// Sends the answer, whole or in pieces.
pub struct Responder {
    stream: TcpStream,
}

impl Responder {
    fn head(&mut self, code: u16, kind: &str, more: &str) -> io::Result<()> {
        let head = format!("HTTP/1.1 {code} {}\r\nContent-Type: {kind}\r\nConnection: close\r\n{more}\r\n", reason(code));
        self.stream.write_all(head.as_bytes())
    }

    pub fn send(mut self, code: u16, kind: &str, body: &[u8]) -> io::Result<()> {
        self.head(code, kind, &format!("Content-Length: {}\r\n", body.len()))?;
        self.stream.write_all(body)?;
        // Hang up gently: closing with unread input would throw away the answer that's on its way.
        self.stream.shutdown(Shutdown::Write)?;
        self.stream.set_read_timeout(Some(Duration::from_millis(500)))?;
        let _ = io::copy(&mut (&self.stream).take(1 << 20), &mut io::sink());
        Ok(())
    }

    pub fn stream(mut self, code: u16, kind: &str) -> io::Result<Stream> {
        self.head(code, kind, "Cache-Control: no-store\r\nTransfer-Encoding: chunked\r\n")?;
        Ok(Stream { to: self.stream })
    }
}

/// An answer in pieces. It's only complete after [`Stream::finish`]; dropping it earlier shows the other side it was cut off.
pub struct Stream {
    to: TcpStream,
}

impl Stream {
    /// Send one piece now. An error means the other side has gone.
    pub fn write(&mut self, piece: &[u8]) -> io::Result<()> {
        if piece.is_empty() {
            return Ok(()); // an empty chunk would mean the end
        }
        let mut to = BufWriter::new(&self.to);
        write!(to, "{:x}\r\n", piece.len())?;
        to.write_all(piece)?;
        to.write_all(b"\r\n")?;
        to.flush()
    }

    pub fn finish(mut self) -> io::Result<()> {
        self.to.write_all(b"0\r\n\r\n")
    }
}

fn reason(code: u16) -> &'static str {
    match code {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        408 => "Request Timeout",
        413 => "Content Too Large",
        429 => "Too Many Requests",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        _ => "Status",
    }
}
