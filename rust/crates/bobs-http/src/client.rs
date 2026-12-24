use crate::{Body, Error, Headers, Url, header, read_head};
use std::io::{BufReader, Write};
use std::net::{Shutdown, TcpStream, ToSocketAddrs};
use std::time::Duration;

#[derive(Clone, Copy, Debug)]
pub struct Timeouts {
    pub connect: Duration,
    /// How long the other side may be silent.
    pub idle: Duration,
}

/// A connection for one request.
pub struct Connection {
    stream: TcpStream,
    place: String,
}

/// Hangs up from another thread, which wakes up whoever is reading.
pub struct Closer(TcpStream);

impl Closer {
    pub fn close(&self) {
        let _ = self.0.shutdown(Shutdown::Both);
    }
}

pub struct Response {
    pub status: u16,
    headers: Headers,
    pub body: Body<BufReader<TcpStream>>,
}

impl Response {
    pub fn header(&self, name: &str) -> Option<&str> {
        header(&self.headers, name)
    }
}

impl Connection {
    pub fn open(url: &Url, timeouts: Timeouts) -> Result<Self, Error> {
        let mut last = None;
        for address in (url.host.as_str(), url.port).to_socket_addrs().map_err(Error::Connect)? {
            match TcpStream::connect_timeout(&address, timeouts.connect) {
                Ok(stream) => {
                    stream.set_nodelay(true)?;
                    stream.set_read_timeout(Some(timeouts.idle))?;
                    stream.set_write_timeout(Some(timeouts.idle))?;
                    return Ok(Connection { stream, place: url.place() });
                }
                Err(e) => last = Some(e),
            }
        }
        Err(last.map_or(Error::BadUrl("the host has no address"), Error::Connect))
    }

    pub fn closer(&self) -> Result<Closer, Error> {
        Ok(Closer(self.stream.try_clone()?))
    }

    /// Send the request and wait for the head of the answer. The body is read from the response. Redirects aren't followed.
    pub fn send(mut self, method: &str, path: &str, headers: &[(&str, &str)], body: &[u8]) -> Result<Response, Error> {
        let mut head = format!("{method} {path} HTTP/1.1\r\nHost: {}\r\nUser-Agent: bobs\r\nConnection: close\r\n", self.place);
        for (name, value) in headers {
            if value.bytes().any(|b| b.is_ascii_control()) {
                return Err(Error::Malformed("a header's value"));
            }
            head += &format!("{name}: {value}\r\n");
        }
        if !body.is_empty() || method != "GET" {
            head += &format!("Content-Length: {}\r\n", body.len());
        }
        head += "\r\n";
        self.stream.write_all(head.as_bytes())?;
        self.stream.write_all(body)?;
        let mut from = BufReader::new(self.stream);
        loop {
            let (first, headers) = read_head(&mut from)?;
            let status = status(&first)?;
            if (100..200).contains(&status) {
                continue; // "carry on", not the answer yet
            }
            let body = if matches!(status, 204 | 304) || method == "HEAD" { Body::empty(from) } else { Body::new(from, &headers, true)? };
            return Ok(Response { status, headers, body });
        }
    }
}

fn status(line: &str) -> Result<u16, Error> {
    let mut parts = line.splitn(3, ' ');
    let ok = parts.next().is_some_and(|v| matches!(v, "HTTP/1.1" | "HTTP/1.0"));
    let code = parts.next().filter(|c| c.len() == 3).and_then(|c| c.parse().ok()).filter(|c| (100..600).contains(c));
    code.filter(|_| ok).ok_or(Error::Malformed("the status line"))
}
