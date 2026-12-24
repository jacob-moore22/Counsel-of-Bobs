use crate::{Error, Headers, content_length, is_chunked, read_line};
use std::io::{self, BufRead, ErrorKind, Read};

/// A body as it arrives. Hanging up before its end is an error, never a short body.
pub struct Body<R> {
    from: R,
    left: Left,
}

enum Left {
    /// This many bytes still to come.
    Bytes(u64),
    /// This many bytes of the current chunk. `first` until the first chunk has started.
    Chunk {
        bytes: u64,
        first: bool,
    },
    /// Everything until the connection closes.
    UntilClosed,
    Nothing,
}

impl<R: BufRead> Body<R> {
    /// `open_ended`: without a length the body lasts until the connection closes, as answers may. Requests may not.
    pub(crate) fn new(from: R, headers: &Headers, open_ended: bool) -> Result<Self, Error> {
        let length = content_length(headers)?;
        let left = match (is_chunked(headers)?, length) {
            (true, Some(_)) => return Err(Error::Malformed("both a length and chunks")),
            (true, None) => Left::Chunk { bytes: 0, first: true },
            (false, Some(n)) => Left::Bytes(n),
            (false, None) if open_ended => Left::UntilClosed,
            (false, None) => Left::Nothing,
        };
        Ok(Body { from, left })
    }

    pub(crate) fn empty(from: R) -> Self {
        Body { from, left: Left::Nothing }
    }

    /// The whole body, if it's no longer than `max`.
    pub fn read_all(self, max: usize) -> Result<Vec<u8>, Error> {
        let mut data = Vec::new();
        self.take(max as u64 + 1).read_to_end(&mut data).map_err(unwrap)?;
        if data.len() > max { Err(Error::TooBig("the body")) } else { Ok(data) }
    }

    /// Move on to the next chunk. Returns its size, 0 at the end.
    fn next_chunk(&mut self, first: bool) -> Result<u64, Error> {
        let mut line = || read_line(&mut self.from, 1024)?.ok_or(Error::Closed);
        if !first && !line()?.is_empty() {
            return Err(Error::Malformed("a chunk is longer than it said"));
        }
        let line = line()?;
        let digits = line.split(|b| *b == b';').next().unwrap_or_default().trim_ascii();
        if digits.is_empty() || digits.len() > 15 || !digits.iter().all(u8::is_ascii_hexdigit) {
            return Err(Error::Malformed("a chunk's size"));
        }
        let size = digits.iter().fold(0, |n, d| n * 16 + u64::from((*d as char).to_digit(16).unwrap_or(0)));
        if size == 0 {
            for _ in 0..crate::MAX_HEADERS {
                if read_line(&mut self.from, crate::MAX_LINE)?.ok_or(Error::Closed)?.is_empty() {
                    return Ok(0);
                }
            }
            return Err(Error::TooBig("the headers"));
        }
        Ok(size)
    }
}

/// Our errors travel inside an `io::Error` while they pass through `Read`.
fn unwrap(e: io::Error) -> Error {
    match e.downcast::<Error>() {
        Ok(ours) => ours,
        Err(e) => e.into(),
    }
}

impl<R: BufRead> Read for Body<R> {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        if into.is_empty() {
            return Ok(0);
        }
        if let Left::Chunk { bytes: 0, first } = self.left {
            self.left = match self.next_chunk(first).map_err(io::Error::other)? {
                0 => Left::Nothing,
                bytes => Left::Chunk { bytes, first: false },
            };
        }
        let left = match &mut self.left {
            Left::Nothing | Left::Bytes(0) => return Ok(0),
            Left::UntilClosed => return self.from.read(into),
            Left::Bytes(left) | Left::Chunk { bytes: left, .. } => left,
        };
        let most = into.len().min(usize::try_from(*left).unwrap_or(usize::MAX));
        let n = self.from.read(&mut into[..most])?;
        if n == 0 {
            return Err(ErrorKind::UnexpectedEof.into());
        }
        *left -= n as u64;
        Ok(n)
    }
}
