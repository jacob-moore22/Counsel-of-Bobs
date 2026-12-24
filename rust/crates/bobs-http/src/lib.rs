//! A small HTTP/1.1 client and server with streaming. Plain HTTP only: it talks to this computer and to machines on
//! the private network, where Tailscale does the encryption.
//!
//! One request per connection. Everything read from the other side has a size limit.

mod body;
mod client;
mod server;
mod url;

pub use body::Body;
pub use client::{Closer, Connection, Response, Timeouts};
pub use server::{Limits, Request, Responder, Server, Stream};
pub use url::Url;

use std::fmt;
use std::io::{self, BufRead, ErrorKind, Read};

/// The longest line in a head, and the most headers.
const MAX_LINE: usize = 16 * 1024;
const MAX_HEADERS: usize = 100;

#[derive(Debug)]
pub enum Error {
    BadUrl(&'static str),
    /// Nobody is listening there.
    Connect(io::Error),
    TimedOut,
    /// The other side hung up too early.
    Closed,
    Malformed(&'static str),
    TooBig(&'static str),
    Io(io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::BadUrl(why) => write!(f, "that address doesn't work: {why}"),
            Error::Connect(e) => write!(f, "couldn't connect: {e}"),
            Error::TimedOut => write!(f, "it took too long to answer"),
            Error::Closed => write!(f, "the connection closed too early"),
            Error::Malformed(what) => write!(f, "the answer wasn't valid HTTP: {what}"),
            Error::TooBig(what) => write!(f, "too big: {what}"),
            Error::Io(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        match e.kind() {
            ErrorKind::WouldBlock | ErrorKind::TimedOut => Error::TimedOut,
            ErrorKind::UnexpectedEof | ErrorKind::ConnectionReset | ErrorKind::BrokenPipe => Error::Closed,
            _ => Error::Io(e),
        }
    }
}

/// One line without its line break, or `None` at the end. More than `max` bytes is an error.
pub fn read_line(from: &mut impl BufRead, max: usize) -> Result<Option<Vec<u8>>, Error> {
    let mut line = Vec::new();
    from.take(max as u64 + 2).read_until(b'\n', &mut line)?;
    if line.is_empty() {
        return Ok(None);
    }
    let ended = line.pop_if(|b| *b == b'\n').is_some();
    if ended {
        line.pop_if(|b| *b == b'\r');
    }
    if line.len() > max {
        return Err(Error::TooBig("a line"));
    }
    Ok(Some(line))
}

type Headers = Vec<(String, String)>;

/// The first line and the headers.
fn read_head(from: &mut impl BufRead) -> Result<(String, Headers), Error> {
    let mut line = || {
        let line = read_line(from, MAX_LINE)?.ok_or(Error::Closed)?;
        String::from_utf8(line).map_err(|_| Error::Malformed("a header isn't text"))
    };
    let first = line()?;
    let mut headers = Headers::new();
    loop {
        let line = line()?;
        if line.is_empty() {
            return Ok((first, headers));
        }
        if headers.len() == MAX_HEADERS {
            return Err(Error::TooBig("the headers"));
        }
        let (name, value) = line.split_once(':').ok_or(Error::Malformed("a header without a colon"))?;
        if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.!#$%&'*+^`|~".contains(&b)) {
            return Err(Error::Malformed("a header's name"));
        }
        headers.push((name.to_ascii_lowercase(), value.trim_matches([' ', '\t']).to_string()));
    }
}

fn header<'a>(headers: &'a Headers, name: &str) -> Option<&'a str> {
    headers.iter().find(|(n, _)| n == name).map(|(_, v)| v.as_str())
}

/// The body's length, if it's given. Two different ones could mean two different things to two programs, so that's refused.
fn content_length(headers: &Headers) -> Result<Option<u64>, Error> {
    let mut found = None;
    for (_, value) in headers.iter().filter(|(n, _)| n == "content-length") {
        if value.is_empty() || !value.bytes().all(|b| b.is_ascii_digit()) {
            return Err(Error::Malformed("the length"));
        }
        let n = value.parse().map_err(|_| Error::Malformed("the length"))?;
        if found.is_some_and(|f| f != n) {
            return Err(Error::Malformed("two lengths"));
        }
        found = Some(n);
    }
    Ok(found)
}

fn is_chunked(headers: &Headers) -> Result<bool, Error> {
    let mut all = headers.iter().filter(|(n, _)| n == "transfer-encoding");
    match (all.next(), all.next()) {
        (None, _) => Ok(false),
        (Some((_, v)), None) if v.eq_ignore_ascii_case("chunked") => Ok(true),
        _ => Err(Error::Malformed("an unknown transfer encoding")),
    }
}

#[cfg(test)]
mod tests;
