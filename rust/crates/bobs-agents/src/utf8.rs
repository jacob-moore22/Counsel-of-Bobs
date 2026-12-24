/// Turns bytes into text piece by piece, when a character can be split over two pieces.
#[derive(Default)]
pub struct Decoder(Vec<u8>);

impl Decoder {
    pub fn add(&mut self, data: &[u8]) -> String {
        self.0.extend(data);
        let mut out = String::new();
        loop {
            match std::str::from_utf8(&self.0) {
                Ok(text) => {
                    out += text;
                    self.0.clear();
                    return out;
                }
                Err(e) => {
                    let good = e.valid_up_to();
                    out += &String::from_utf8_lossy(&self.0[..good]);
                    let Some(bad) = e.error_len() else {
                        self.0.drain(..good); // the start of a character; the rest is on its way
                        return out;
                    };
                    out.push(char::REPLACEMENT_CHARACTER);
                    self.0.drain(..good + bad);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Decoder;

    #[test]
    fn split_characters_are_joined() {
        let data = "né 日本 💻!".as_bytes();
        for size in 1..5 {
            let mut decoder = Decoder::default();
            let text: String = data.chunks(size).map(|c| decoder.add(c)).collect();
            assert_eq!(text, "né 日本 💻!");
        }
        assert_eq!(Decoder::default().add(b"a\xffb\xc3("), "a\u{FFFD}b\u{FFFD}(");
    }
}
