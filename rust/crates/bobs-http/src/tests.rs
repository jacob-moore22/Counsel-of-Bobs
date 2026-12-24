use super::*;
use std::io::{Cursor, Write};
use std::net::TcpStream;
use std::sync::mpsc;
use std::time::{Duration, Instant};

const FAST: Timeouts = Timeouts { connect: Duration::from_secs(2), idle: Duration::from_secs(5) };

fn serve(limits: Limits, handler: impl Fn(Request, Responder) + Send + Sync + 'static) -> (Server, Url) {
    let server = Server::start("127.0.0.1:0".parse().unwrap(), limits, handler).unwrap();
    let url = Url::parse(&format!("http://{}/x", server.address())).unwrap();
    (server, url)
}

fn raw(url: &Url, send: &[u8]) -> String {
    let mut stream = TcpStream::connect(url.place()).unwrap();
    stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    let _ = stream.write_all(send);
    let mut out = Vec::new();
    let _ = stream.read_to_end(&mut out);
    String::from_utf8_lossy(&out).into_owned()
}

fn body(headers: &str, data: &[u8]) -> Result<Vec<u8>, Error> {
    let (_, headers) = read_head(&mut Cursor::new(format!("x\r\n{headers}\r\n")))?;
    Body::new(Cursor::new(data), &headers, true)?.read_all(1000)
}

#[test]
fn addresses() {
    let ok = |t: &str| Url::parse(t).unwrap();
    assert_eq!(ok("http://a.b:81/v1/x?y=1"), Url { host: "a.b".into(), port: 81, path: "/v1/x?y=1".into() });
    assert_eq!((ok("http://a").port, ok("http://a").path.as_str()), (80, "/"));
    assert_eq!(ok("http://[::1]:8/").place(), "[::1]:8");
    for bad in [
        "https://a/",
        "a",
        "http://",
        "http://:1/",
        "http://u:p@a/",
        "http://a:0/",
        "http://a:99999/",
        "http://a:+1/",
        "http://a/\r\nX: y",
        "http://a b/",
        "http://[::1",
        "http://[::1]x/",
    ] {
        assert!(Url::parse(bad).is_err(), "{bad}");
    }
}

#[test]
fn a_request_and_its_answer() {
    let (_server, url) = serve(Limits::default(), |r, to| {
        let text = format!("{} {} {} {}", r.method, r.path, r.header("x-a").unwrap_or("-"), String::from_utf8_lossy(&r.body));
        to.send(200, "text/plain", text.as_bytes()).unwrap();
    });
    let answer = Connection::open(&url, FAST).unwrap().send("POST", &url.path, &[("X-A", "1")], b"hello").unwrap();
    assert_eq!((answer.status, answer.header("content-type")), (200, Some("text/plain")));
    assert_eq!(answer.body.read_all(100).unwrap(), b"POST /x 1 hello");
    assert!(Connection::open(&url, FAST).unwrap().send("GET", "/", &[("X-A", "1\r\nX-B: 2")], b"").is_err());
}

#[test]
fn pieces_arrive_while_the_answer_is_still_being_made() {
    let (go, wait) = mpsc::channel::<()>();
    let wait = std::sync::Mutex::new(wait);
    let (_server, url) = serve(Limits::default(), move |_, to| {
        let mut to = to.stream(200, "text/event-stream").unwrap();
        to.write(b"one\n").unwrap();
        wait.lock().unwrap().recv().unwrap();
        to.write(b"two\n").unwrap();
        to.finish().unwrap();
    });
    let answer = Connection::open(&url, FAST).unwrap().send("GET", "/", &[], b"").unwrap();
    let mut lines = std::io::BufReader::new(answer.body);
    assert_eq!(read_line(&mut lines, 10).unwrap().unwrap(), b"one"); // the server is still waiting for us here
    go.send(()).unwrap();
    assert_eq!(read_line(&mut lines, 10).unwrap().unwrap(), b"two");
    assert!(read_line(&mut lines, 10).unwrap().is_none());
}

#[test]
fn a_cut_off_answer_is_an_error() {
    let (_server, url) = serve(Limits::default(), |_, to| to.stream(200, "x").unwrap().write(b"half").unwrap());
    let answer = Connection::open(&url, FAST).unwrap().send("GET", "/", &[], b"").unwrap();
    assert!(matches!(answer.body.read_all(100), Err(Error::Closed)));
    assert!(matches!(body("content-length: 5\r\n", b"four"), Err(Error::Closed)));
    assert_eq!(body("content-length: 4\r\n", b"fourmore").unwrap(), b"four");
    assert_eq!(body("", b"until closed").unwrap(), b"until closed");
}

#[test]
fn closing_from_another_thread_ends_a_silent_wait() {
    let (_server, url) = serve(Limits::default(), |_, _to| std::thread::sleep(Duration::from_secs(3)));
    let connection = Connection::open(&url, FAST).unwrap();
    let closer = connection.closer().unwrap();
    let start = Instant::now();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(50));
        closer.close();
    });
    assert!(connection.send("GET", "/", &[], b"").is_err());
    assert!(start.elapsed() < Duration::from_secs(2));
}

#[test]
fn chunks() {
    let chunked = |data: &[u8]| body("transfer-encoding: chunked\r\n", data);
    assert_eq!(chunked(b"3\r\nabc\r\nA;x=1\r\n0123456789\r\n0\r\nT: 1\r\n\r\n").unwrap(), b"abc0123456789");
    for bad in [
        &b"3\r\nabcd\r\n0\r\n\r\n"[..],
        b"x\r\n",
        b"-1\r\n",
        b"+3\r\nabc\r\n0\r\n\r\n",
        b"ffffffffffffffffff\r\n",
        b"3\r\nabc\r\n",
        b"3\r\nabc\r\n0\r\n",
        b"",
    ] {
        assert!(chunked(bad).is_err(), "{}", String::from_utf8_lossy(bad));
    }
    assert!(matches!(chunked(b"3E9\r\n"), Err(Error::Closed)));
    assert!(matches!(body("content-length: 1001\r\n", &[0; 1001]), Err(Error::TooBig(_))));
}

#[test]
fn requests_that_could_be_read_two_ways_are_refused() {
    let (_server, url) = serve(Limits { body: 10, ..Limits::default() }, |_, to| to.send(200, "x", b"").unwrap());
    let status = |send: &str| raw(&url, send.as_bytes()).get(9..12).unwrap_or("none").to_string();
    assert_eq!(status("POST / HTTP/1.1\r\nContent-Length: 2\r\n\r\nok"), "200");
    for bad in [
        "GET / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nxx",
        "GET / HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        "GET / HTTP/1.1\r\nTransfer-Encoding: gzip, chunked\r\n\r\n",
        "GET / HTTP/1.1\r\nContent-Length: +1\r\n\r\nx",
        "GET / HTTP/1.1\r\nBad Name: 1\r\n\r\n",
        "GET / HTTP/1.1\r\n folded: 1\r\n\r\n",
        "GET / HTTP/2\r\n\r\n",
        "GET nopath HTTP/1.1\r\n\r\n",
        "GET / extra HTTP/1.1\r\n\r\n",
    ] {
        assert_eq!(status(bad), "400", "{bad}");
    }
    assert_eq!(status("POST / HTTP/1.1\r\nContent-Length: 11\r\n\r\n01234567890"), "413");
    assert_eq!(status(&format!("GET / HTTP/1.1\r\nA: {}\r\n\r\n", "x".repeat(MAX_LINE))), "413");
    assert_eq!(status(&format!("GET / HTTP/1.1\r\n{}\r\n", "A: 1\r\n".repeat(MAX_HEADERS + 1))), "413");
}

#[test]
fn slow_and_too_many_connections_are_let_go() {
    let limits = Limits { connections: 1, request: Duration::from_millis(300), ..Limits::default() };
    let (_server, url) = serve(limits, |_, to| to.send(200, "x", b"").unwrap());
    let mut slow = TcpStream::connect(url.place()).unwrap();
    slow.write_all(b"GET / HT").unwrap();
    std::thread::sleep(Duration::from_millis(50));
    assert!(raw(&url, b"GET / HTTP/1.1\r\n\r\n").contains("503"));
    let mut out = String::new();
    slow.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    let _ = slow.read_to_string(&mut out);
    assert!(out.contains("408"), "{out}");
    let end = Instant::now() + Duration::from_secs(3);
    while !raw(&url, b"GET / HTTP/1.1\r\n\r\n").contains("200") {
        assert!(Instant::now() < end, "the slot never came free");
    }
}

/// Garbage may be refused, but never panic, hang or give more than was sent.
#[test]
fn random_input_never_breaks_the_reader() {
    let mut seed = 0x9e37_79b9_7f4a_7c15_u64;
    let mut random = move || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed as usize
    };
    let parts: [&[u8]; 14] = [
        b"HTTP/1.1 200 OK",
        b"\r\n",
        b"\n",
        b"Content-Length: ",
        b"Transfer-Encoding: chunked",
        b"0",
        b"5",
        b"ffff",
        b":",
        b"\0",
        b"\xff\xfe",
        b"\r",
        b" ",
        b"abc",
    ];
    for _ in 0..50_000 {
        let mut data = Vec::new();
        for _ in 0..random() % 24 {
            data.extend(parts[random() % parts.len()]);
        }
        if !data.is_empty() && random() % 3 == 0 {
            let at = random() % data.len();
            data[at] = random() as u8;
        }
        let mut from = Cursor::new(&data);
        if let Ok((_, headers)) = read_head(&mut from)
            && let Ok(body) = Body::new(from, &headers, true)
            && let Ok(got) = body.read_all(500)
        {
            assert!(got.len() <= data.len());
        }
    }
}
