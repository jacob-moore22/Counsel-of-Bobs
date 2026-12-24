use crate::Error;
use std::fmt;

/// A plain `http://` address.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Url {
    pub host: String,
    pub port: u16,
    /// Starts with `/`.
    pub path: String,
}

impl Url {
    pub fn parse(text: &str) -> Result<Self, Error> {
        let rest = text.strip_prefix("http://").ok_or(Error::BadUrl("it must start with http://"))?;
        if !rest.bytes().all(|b| b.is_ascii_graphic()) {
            return Err(Error::BadUrl("it has a space or a special character in it"));
        }
        let (place, path) = rest.find('/').map_or((rest, "/"), |i| rest.split_at(i));
        if place.contains(['@', '?', '#']) || path.contains('#') {
            return Err(Error::BadUrl("only a host, a port and a path are allowed"));
        }
        let (host, port) = if let Some(v6) = place.strip_prefix('[') {
            let (host, after) = v6.split_once(']').ok_or(Error::BadUrl("a [ without a ]"))?;
            (host, if after.is_empty() { None } else { Some(after.strip_prefix(':').ok_or(Error::BadUrl("the port"))?) })
        } else {
            place.split_once(':').map_or((place, None), |(h, p)| (h, Some(p)))
        };
        if host.is_empty() {
            return Err(Error::BadUrl("the host is missing"));
        }
        let port = match port {
            None => 80,
            Some(p) if p.bytes().all(|b| b.is_ascii_digit()) => p.parse().ok().filter(|p| *p != 0).ok_or(Error::BadUrl("the port"))?,
            Some(_) => return Err(Error::BadUrl("the port")),
        };
        Ok(Url { host: host.to_string(), port, path: path.to_string() })
    }

    /// Host and port, as they go in the `Host` header.
    pub fn place(&self) -> String {
        if self.host.contains(':') { format!("[{}]:{}", self.host, self.port) } else { format!("{}:{}", self.host, self.port) }
    }
}

impl fmt::Display for Url {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "http://{}{}", self.place(), self.path)
    }
}
