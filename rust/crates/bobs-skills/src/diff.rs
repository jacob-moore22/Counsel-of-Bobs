//! What changed between two texts, line by line.

const MOST: usize = 3000;

/// Each line with ` `, `+` or `-` in front of it. Very long texts are shown as replaced where they differ.
pub fn lines(old: &str, new: &str) -> Vec<(char, String)> {
    let (old, new): (Vec<&str>, Vec<&str>) = (old.lines().collect(), new.lines().collect());
    let start = old.iter().zip(&new).take_while(|(a, b)| a == b).count();
    let end = old[start..].iter().rev().zip(new[start..].iter().rev()).take_while(|(a, b)| a == b).count();
    let (a, b) = (&old[start..old.len() - end], &new[start..new.len() - end]);
    let line = |mark: char| move |l: &&str| (mark, l.to_string());
    let mut out: Vec<_> = old[..start].iter().map(line(' ')).collect();
    if a.len() > MOST || b.len() > MOST {
        out.extend(a.iter().map(line('-')));
        out.extend(b.iter().map(line('+')));
    } else {
        // best[i][j]: the most lines that a[i..] and b[j..] have in common, in order.
        let wide = b.len() + 1;
        let mut best = vec![0u16; (a.len() + 1) * wide];
        for i in (0..a.len()).rev() {
            for j in (0..b.len()).rev() {
                let below = best[(i + 1) * wide + j].max(best[i * wide + j + 1]);
                best[i * wide + j] = if a[i] == b[j] { best[(i + 1) * wide + j + 1] + 1 } else { below };
            }
        }
        let (mut i, mut j) = (0, 0);
        while i < a.len() || j < b.len() {
            if i < a.len() && j < b.len() && a[i] == b[j] {
                out.push((' ', a[i].into()));
                (i, j) = (i + 1, j + 1);
            } else if i < a.len() && (j == b.len() || best[(i + 1) * wide + j] >= best[i * wide + j + 1]) {
                out.push(('-', a[i].into()));
                i += 1;
            } else {
                out.push(('+', b[j].into()));
                j += 1;
            }
        }
    }
    out.extend(old[old.len() - end..].iter().map(line(' ')));
    out
}

#[test]
fn a_change_shows_what_went_and_what_came() {
    let show = |old, new| lines(old, new).into_iter().map(|(mark, l)| format!("{mark}{l}")).collect::<Vec<_>>().join("|");
    assert_eq!(show("a\nb\nc\nd\n", "a\nx\nc\nd\ne\n"), " a|-b|+x| c| d|+e");
    assert_eq!(show("", "a\n"), "+a");
    assert_eq!(show("a\na\n", "a\n"), " a|-a");
    assert_eq!(show("same\n", "same\n"), " same");
}
