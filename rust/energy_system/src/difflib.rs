//! Python's `difflib`: the `SequenceMatcher` `suggest` compares written names with, and `get_close_matches`.
//!
//! A matcher works over Unicode code points, as Python's strings do. `autojunk` drops elements of `b` that occur
//! more than `len(b) // 100 + 1` times once `b` has at least 200 elements. `get_close_matches` sets `a` to one
//! candidate and `b` to the written word, keeps every candidate whose `ratio()` reaches the cutoff, and returns the
//! best `n` by `(score, candidate)`; a tie in score therefore goes to the candidate that sorts last.

use std::collections::HashMap;

/// `difflib.Match`: one matching block of two sequences, `a[a..a + size]` equal to `b[b..b + size]`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Match {
    /// The start of the block in `a`.
    pub a: usize,
    /// The start of the block in `b`.
    pub b: usize,
    /// The length of the block.
    pub size: usize,
}

/// `difflib.SequenceMatcher`: the longest common blocks of two sequences of characters.
///
/// `suggest` uses no junk predicate, so `bjunk` is empty; `autojunk` is still Python's own popular-element
/// heuristic and acts only on a `b` of 200 characters or more.
#[derive(Debug, Clone)]
pub struct SequenceMatcher {
    /// `a`: the candidate, set by `set_seq1`.
    a: Vec<char>,
    /// `b`: the written word, set by `set_seq2`.
    b: Vec<char>,
    /// `b2j`: the positions of every element of `b`; popular elements hold an empty list.
    b2j: HashMap<char, Vec<usize>>,
    /// `autojunk`: whether the popular-element heuristic is on, as Python's default has it.
    autojunk: bool,
    /// `matching_blocks`: the blocks, cached after the first call to `get_matching_blocks`.
    matching_blocks: Option<Vec<Match>>,
    /// `fullbcount`: the element counts of `b`, cached for `quick_ratio`.
    fullbcount: Option<HashMap<char, usize>>,
}

impl SequenceMatcher {
    /// `SequenceMatcher(None, a, b)`: hold both sequences and index the second one.
    pub fn new(a: &str, b: &str) -> Self {
        let mut matcher = Self {
            a: Vec::new(),
            b: Vec::new(),
            b2j: HashMap::new(),
            autojunk: true,
            matching_blocks: None,
            fullbcount: None,
        };
        matcher.set_seq2(b);
        matcher.set_seq1(a);
        matcher
    }

    /// `SequenceMatcher.set_seq1`: set `a` and clear the blocks computed from the pair.
    pub fn set_seq1(&mut self, a: &str) {
        self.a = a.chars().collect();
        self.matching_blocks = None;
    }

    /// `SequenceMatcher.set_seq2`: set `b`, build `b2j` with `autojunk`, and clear the pair's caches.
    pub fn set_seq2(&mut self, b: &str) {
        self.b = b.chars().collect();
        let mut b2j: HashMap<char, Vec<usize>> = HashMap::new();
        for (index, element) in self.b.iter().enumerate() {
            b2j.entry(*element).or_default().push(index);
        }
        if self.autojunk && self.b.len() >= 200 {
            let threshold = self.b.len() / 100 + 1;
            let popular: Vec<char> =
                b2j.iter().filter(|(_, positions)| positions.len() > threshold).map(|(element, _)| *element).collect();
            for element in popular {
                b2j.insert(element, Vec::new());
            }
        }
        self.b2j = b2j;
        self.matching_blocks = None;
        self.fullbcount = None;
    }

    /// `SequenceMatcher.real_quick_ratio`: the upper bound from the two lengths alone.
    pub fn real_quick_ratio(&self) -> f64 {
        calculate_ratio(self.a.len().min(self.b.len()), self.a.len() + self.b.len())
    }

    /// `SequenceMatcher.quick_ratio`: the upper bound from the multiset intersection of `a` and `b`.
    pub fn quick_ratio(&mut self) -> f64 {
        let counts = match &self.fullbcount {
            Some(counts) => counts.clone(),
            None => {
                let mut counts: HashMap<char, usize> = HashMap::new();
                for element in &self.b {
                    *counts.entry(*element).or_default() += 1;
                }
                self.fullbcount = Some(counts.clone());
                counts
            }
        };
        let mut available: HashMap<char, i64> = HashMap::new();
        let mut matches = 0usize;
        for element in &self.a {
            let number = match available.get(element) {
                Some(number) => *number,
                None => *counts.get(element).unwrap_or(&0) as i64,
            };
            available.insert(*element, number - 1);
            if number > 0 {
                matches += 1;
            }
        }
        calculate_ratio(matches, self.a.len() + self.b.len())
    }

    /// `SequenceMatcher.ratio`: `2.0 * matches / (len(a) + len(b))`, over the matching blocks.
    pub fn ratio(&mut self) -> f64 {
        let matches: usize = self.get_matching_blocks().iter().map(|block| block.size).sum();
        calculate_ratio(matches, self.a.len() + self.b.len())
    }

    /// `SequenceMatcher.find_longest_match`: the earliest longest junk-free block in the four bounds.
    pub fn find_longest_match(&self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Match {
        let ahi = ahi.min(self.a.len());
        let bhi = bhi.min(self.b.len());
        let alo = alo.min(ahi);
        let blo = blo.min(bhi);
        let mut best = Match { a: alo, b: blo, size: 0 };
        let mut j2len: HashMap<usize, usize> = HashMap::new();
        let nothing: Vec<usize> = Vec::new();
        for i in alo..ahi {
            let mut new_j2len: HashMap<usize, usize> = HashMap::new();
            let positions = self.b2j.get(&self.a[i]).unwrap_or(&nothing);
            for &j in positions {
                if j < blo {
                    continue;
                }
                if j >= bhi {
                    break;
                }
                let previous = j.checked_sub(1).and_then(|key| j2len.get(&key)).copied().unwrap_or(0);
                let size = previous + 1;
                new_j2len.insert(j, size);
                if size > best.size {
                    best = Match { a: (i + 1).saturating_sub(size), b: (j + 1).saturating_sub(size), size };
                }
            }
            j2len = new_j2len;
        }
        self.extend_match(&mut best, alo, ahi, blo, bhi)
    }

    /// Extend the winning block by equal non-junk elements on both ends, as `find_longest_match` does.
    fn extend_match(&self, best: &mut Match, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Match {
        while best.a > alo && best.b > blo && self.a[best.a - 1] == self.b[best.b - 1] {
            best.a -= 1;
            best.b -= 1;
            best.size += 1;
        }
        while best.a + best.size < ahi
            && best.b + best.size < bhi
            && self.a[best.a + best.size] == self.b[best.b + best.size]
        {
            best.size += 1;
        }
        *best
    }

    /// `SequenceMatcher.get_matching_blocks`: the sorted, adjacent-collapsed blocks and Python's final dummy block.
    pub fn get_matching_blocks(&mut self) -> Vec<Match> {
        if let Some(blocks) = &self.matching_blocks {
            return blocks.clone();
        }
        let la = self.a.len();
        let lb = self.b.len();
        let mut queue = vec![(0usize, la, 0usize, lb)];
        let mut blocks: Vec<Match> = Vec::new();
        while let Some((alo, ahi, blo, bhi)) = queue.pop() {
            let block = self.find_longest_match(alo, ahi, blo, bhi);
            if block.size == 0 {
                continue;
            }
            blocks.push(block);
            if alo < block.a && blo < block.b {
                queue.push((alo, block.a, blo, block.b));
            }
            if block.a + block.size < ahi && block.b + block.size < bhi {
                queue.push((block.a + block.size, ahi, block.b + block.size, bhi));
            }
        }
        blocks.sort();
        let collapsed = collapse_adjacent_blocks(&blocks, la, lb);
        self.matching_blocks = Some(collapsed.clone());
        collapsed
    }
}

/// Collapse adjacent equal blocks, then append `Match(la, lb, 0)`, as `get_matching_blocks` does.
fn collapse_adjacent_blocks(blocks: &[Match], la: usize, lb: usize) -> Vec<Match> {
    let mut collapsed = Vec::new();
    let mut current = Match { a: 0, b: 0, size: 0 };
    for &block in blocks {
        if current.a + current.size == block.a && current.b + current.size == block.b {
            current.size += block.size;
        } else {
            if current.size != 0 {
                collapsed.push(current);
            }
            current = block;
        }
    }
    if current.size != 0 {
        collapsed.push(current);
    }
    collapsed.push(Match { a: la, b: lb, size: 0 });
    collapsed
}

/// `difflib._calculate_ratio`: twice the matches over the total length, or one for two empty sequences.
fn calculate_ratio(matches: usize, length: usize) -> f64 {
    if length == 0 {
        1.0
    } else {
        2.0 * matches as f64 / length as f64
    }
}

/// `difflib.get_close_matches`: the best `n` candidates whose ratio reaches `cutoff`, score first then name.
pub fn get_close_matches(word: &str, possibilities: &[String], n: usize, cutoff: f64) -> Vec<String> {
    if n == 0 || !(0.0..=1.0).contains(&cutoff) {
        return Vec::new();
    }
    let mut matcher = SequenceMatcher::new("", word);
    let mut scored: Vec<(f64, String)> = Vec::new();
    for candidate in possibilities {
        matcher.set_seq1(candidate);
        if matcher.real_quick_ratio() >= cutoff && matcher.quick_ratio() >= cutoff {
            let score = matcher.ratio();
            if score >= cutoff {
                scored.push((score, candidate.clone()));
            }
        }
    }
    scored.sort_by(|left, right| right.0.total_cmp(&left.0).then_with(|| right.1.cmp(&left.1)));
    scored.truncate(n);
    scored.into_iter().map(|(_, candidate)| candidate).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A tie in score goes to the candidate that sorts last, and only the best three are offered.
    #[test]
    fn equal_scores_are_taken_in_reverse_name_order() {
        let possibilities: Vec<String> =
            ["ABCE", "ABDE", "ABXD", "ABYD", "ABZD"].iter().map(|text| (*text).to_string()).collect();
        assert_eq!(get_close_matches("ABCD", &possibilities, 3, 0.6), vec!["ABZD", "ABYD", "ABXD"]);
    }

    /// The popular-element heuristic of a `b` of 200 characters is Python's, not a full popular-character ban.
    #[test]
    fn autojunk_matches_python_on_a_long_word() {
        let word = format!("{}{}", "a".repeat(200), "bcd");
        let candidate = "abcd".to_string();
        let mut matcher = SequenceMatcher::new(&candidate, &word);
        assert_eq!(matcher.ratio(), 0.03864734299516908);
    }

    /// `find_longest_match` and `get_matching_blocks` keep Python's earliest-block and adjacency rules.
    #[test]
    fn matching_blocks_are_python_s() {
        let mut matcher = SequenceMatcher::new("abxcd", "abcd");
        assert_eq!(matcher.find_longest_match(0, 5, 0, 4), Match { a: 0, b: 0, size: 2 });
        assert_eq!(
            matcher.get_matching_blocks(),
            vec![Match { a: 0, b: 0, size: 2 }, Match { a: 3, b: 2, size: 2 }, Match { a: 5, b: 4, size: 0 }]
        );
    }
}
