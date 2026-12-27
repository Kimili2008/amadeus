/* OPEN-BOARD: the tutor's handwriting. Letters, figures and common signs are set in Kalam, Chinese in LXGW WenKai (board.css has the files);
   Kalam's widths are in KALAM, so that the place of every sign is known without a page. Signs Kalam has not (Greek, arrows, operators) and
   the lines of drawings are pen strokes: each is one or more strokes (y down, baseline 0, x-height 10), drawn as an outline whose
   width breathes. The same text and seed always give the same strokes, so the board only keeps the text. No page access here:
   the result is a list of parts {d, c, w?} (w = a stroked line, otherwise a filled outline) or {t, x, y, s, c} for signs without a glyph. */
(function () {
  'use strict';
  const O6 = '5,-15.6 1.8,-12.6 1,-7 2.4,-1 5,-0.2 8.2,-3.4 8.8,-9 7.4,-14 4.6,-15.6 3.4,-14.8', CO = '6.6,-16 2.6,-13.4 0.9,-7.8 2.6,-1.8 6.2,0 10.2,-2.6 11.8,-8.4 10,-14 6.4,-16 4.8,-15.4';
  const G = {
    a: [11.4, '8.5,-8 5.5,-10 2,-8 0.8,-4 2.4,-0.4 5.4,-1 8,-5 8.7,-9 8.7,-9 8.3,-4 8.8,-0.8 10.6,-0.6'],
    b: [10.4, '1.5,-18 1.2,-9 1.2,-0.5 1.2,-0.5 1.8,-6 4.5,-9.6 8,-7.8 8.4,-3.6 6,-0.2 3,0 1.2,-1.6'],
    c: [9.4, '8,-8 5.5,-10 2,-8 0.8,-4.5 2.2,-0.8 5.4,0 8.6,-1.8'],
    d: [11.6, '8.2,-8 5.4,-9.8 2,-7.8 0.8,-4 2.4,-0.4 5.4,-0.8 8,-4.5 9,-11 9.4,-18.5 9.4,-18.5 8.7,-8 8.8,-1.5 10.6,-0.4'],
    e: [9.6, '1.2,-5 5,-5.4 8,-7.2 6.8,-9.8 4,-9.8 1.3,-6.8 1.2,-3 3.6,-0.1 6.4,-0.3 9,-2.2'],
    f: [9.4, '9.6,-16.4 7.8,-18.4 5.8,-16.5 4.9,-10 4.2,-3 3.2,3.6 1.2,5.4 -0.4,4.2;1.2,-9.4 4.6,-9.9 8,-10'],
    g: [10, '8.2,-8 5.4,-10 2,-8 0.9,-4.5 2.6,-1 5.6,-1.6 8,-5.5 8.6,-9.4 8.6,-9.4 8.4,-2 7.4,4 4.4,6 1,4.4'],
    h: [10.4, '1.6,-18 1.3,-9 1.2,0 1.2,0 2,-6 5,-9.6 7.6,-8 7.7,-4 7.8,-0.8 9.4,-0.4'],
    i: [4.6, '1.6,-9.6 1.3,-4 1.7,-0.8 3.4,-0.5;1.9,-14.2 2.2,-13.6'],
    j: [5.6, '3.6,-9.6 3.6,-2 2.8,4.2 0.6,6 -1.4,4.8;3.8,-14.2 4.1,-13.6'],
    k: [9, '1.4,-18 1.1,-9 1,0;7.4,-9.8 4,-6.6 1.3,-4.8 1.3,-4.8 4.4,-2.6 8,0'],
    l: [4.4, '1.8,-18 1.4,-9 1.5,-2 3.2,-0.4'],
    m: [14, '1,-9.8 1.2,-5 1,0 1,0 1.8,-6 4,-9.6 6,-8.4 6,-4 5.9,0 5.9,0 6.8,-6 9,-9.6 11.2,-8.2 11.2,-4 11.4,-0.8 13,-0.4'],
    n: [10, '1,-9.8 1.2,-5 1,0 1,0 1.9,-6 4.8,-9.6 7.2,-8.2 7.3,-4 7.5,-0.8 9,-0.4'],
    o: [9.8, '5,-9.8 1.9,-8.2 0.8,-4.6 2.4,-0.6 5.4,-0.2 8.2,-3.4 7.8,-7.8 5,-9.9 3.6,-9.6'],
    p: [10, '1.4,-9.6 1.2,-2 0.8,6.5;1.4,-7 4.6,-10 8,-8 8.2,-4 5.6,-0.4 1.4,-1'],
    q: [10.4, '8.2,-8 5.4,-10 2,-8 0.9,-4.5 2.6,-0.8 5.6,-1.6 8,-5.5 8.6,-9.6 8.6,-9.6 8.3,-2 8.3,6.4 10.2,4.4'],
    r: [7.4, '1,-9.8 1.3,-5 1.1,0 1.1,0 1.8,-5.6 4.4,-9.4 6.8,-9'],
    s: [7.8, '6.6,-8.8 4,-10 1.6,-8.2 3,-5.8 5.8,-4 6.4,-1.6 3.8,0 0.8,-1'],
    t: [7.4, '3.4,-15 3,-7 3.2,-1.4 5.2,-0.2 7,-1.4;0,-9.8 3.5,-10.2 6.8,-10.2'],
    u: [10.6, '1.2,-9.8 1,-4 2.6,-0.4 5.4,-1 7.6,-5 8,-9.8 8,-9.8 7.8,-3 8.4,-0.6 10,-0.4'],
    v: [9.4, '0.8,-9.8 2.4,-4.6 4.2,-0.2 4.2,-0.2 6.4,-5 8.4,-10'],
    w: [12.6, '0.6,-9.8 1.8,-3 3.6,-0.2 5.8,-4 6.4,-8.4 6.8,-3 8.8,-0.2 11.2,-4 11.6,-9.8'],
    x: [9.6, '0.8,-8.8 2.6,-9.8 4.4,-5.6 6,-0.6 8.6,-1.2;8.6,-9.6 4.6,-5 0.4,-0.2'],
    y: [9.6, '1,-9.8 1.4,-5.4 4,-3.6 7.4,-6.4 8.4,-9.8 8.4,-9.8 8,-2 6.4,4.4 3.4,6 0.6,4.4'],
    z: [9, '0.8,-9.4 4.4,-9.9 7.8,-9.7 7.8,-9.7 4.2,-5 0.6,-0.2 0.6,-0.2 4.6,-0.6 8.2,-0.2'],
    A: [12, '0,0 3.6,-9 6.2,-16.5 6.2,-16.5 8.6,-8 11,0;2.2,-5.4 6,-6 9.8,-5.8'],
    B: [11.2, '1.8,-15.6 1.5,-8 1.2,0;0.2,-15.4 4.6,-16.8 8.4,-14.6 7.2,-10.4 2.4,-8.6 2.4,-8.6 7.8,-8 9.8,-4.6 7.2,-0.8 0.8,0'],
    C: [12, '10.6,-13.4 8,-16 4.2,-14.6 1.2,-9.6 1.4,-3.6 4.6,-0.2 8.4,-0.8 11,-3'],
    D: [12.8, '1.8,-15.8 1.5,-8 1.2,0;0.2,-15.6 5.4,-16 10,-12.4 10.8,-7.4 8.2,-2 3.4,0 0.6,0'],
    E: [10.4, '9,-16 5,-16 1.6,-15.6 1.6,-15.6 1.3,-8 1.2,-0.2 1.2,-0.2 5,-0.2 9,-0.6;1.4,-8.4 4.6,-8.8 7.8,-8.7'],
    F: [9.8, '9,-16 5,-16 1.6,-15.6 1.6,-15.6 1.3,-8 1,0.2;1.4,-8.4 4.4,-8.8 7.4,-8.7'],
    G: [12.8, '10.8,-13.2 8,-16 4.2,-14.6 1.2,-9.6 1.6,-3.2 5,-0.2 8.8,-1.6 10.6,-6.8 10.6,-6.8 8.4,-7 6.4,-6.8'],
    H: [12.2, '1.6,-16 1.4,-8 1.1,0;10.4,-16.2 10.2,-8 10,0;1.4,-8.2 6,-8.6 10.2,-8.4'],
    I: [7, '3.2,-16 3,-8 2.8,0;0.4,-15.9 5.8,-16.3;0,0 5.6,-0.3'],
    J: [9.4, '3.4,-15.9 8.8,-16.2;6.6,-16 6.6,-6 5.2,-1 2.4,0 0.4,-2.4'],
    K: [11, '1.8,-16 1.5,-8 1.2,0;9.6,-16 5.4,-10.6 1.7,-7.2 1.7,-7.2 5.4,-4 10,0'],
    L: [9.6, '1.8,-16 1.4,-8 1.3,-0.2 1.3,-0.2 5,-0.2 8.6,-0.6'],
    M: [14.8, '1,0 1.8,-8 2.4,-16 2.4,-16 5,-9 7.2,-4 7.2,-4 9.8,-10 12,-16.2 12,-16.2 12.6,-8 13.2,0'],
    N: [12.6, '1.2,0 1.4,-8 1.6,-16 1.6,-16 6,-8 10.2,-0.2 10.2,-0.2 10.4,-8 10.8,-16.2'],
    O: [13.2, CO], Q: [13.4, CO + ';7.2,-4.4 9.4,-1.4 12.2,1.2'],
    P: [10.4, '1.8,-15.6 1.5,-8 1.2,0;0.2,-15.4 4.6,-16.6 8.8,-14.6 8.8,-10.4 5.6,-7.8 1.6,-7.6'],
    R: [11, '1.8,-15.6 1.5,-8 1.2,0;0.2,-15.4 4.6,-16.6 8.6,-14.6 8.4,-10.6 5.2,-8.2 1.6,-8 1.6,-8 5.4,-4.4 10,0'],
    S: [10.2, '9,-13.8 6.4,-16.1 2.8,-15 1.8,-11.8 4.8,-8.8 8,-6.4 8.4,-2.6 5,0 0.8,-1.8'],
    T: [11, '0.4,-15.8 5.4,-16.2 10.6,-16;5.6,-16 5.4,-8 5.2,0'],
    U: [12, '1.4,-16 1.2,-8 2.2,-1.8 5.4,0 8.8,-2 10,-8 10.3,-16.2'],
    V: [11.4, '0.6,-16 3,-8 5.4,0 5.4,0 8,-8 10.8,-16.2'],
    W: [16.2, '0.6,-16 2.2,-8 4,0 4,0 6.2,-7 8,-13 8,-13 9.6,-7 11.6,0 11.6,0 13.8,-8 15.4,-16.2'],
    X: [11.2, '0.8,-16 5.4,-8 10.4,0;10,-16.2 5.2,-8 0.4,0'],
    Y: [10.8, '0.6,-16 2.8,-11.6 5.2,-8 5.2,-8 7.8,-12 10,-16.2;5.2,-8 5,-4 4.8,0'],
    Z: [11, '0.8,-15.6 5.4,-16 9.6,-15.8 9.6,-15.8 5.2,-8 0.5,-0.2 0.5,-0.2 5.2,-0.4 10.2,-0.2'],
    0: [10.2, O6], 1: [5.6, '0.8,-12.4 3.6,-15.6 3.6,-15.6 3.4,-8 3.2,0'],
    2: [10.2, '1,-12.4 3.2,-15.6 7,-14.8 7.4,-11 4.4,-6 0.6,-0.4 0.6,-0.4 4.6,-0.9 9,-0.4'],
    3: [9.8, '1.4,-13.6 4,-15.8 7.4,-14.4 7,-10.6 3.6,-8.6 3.6,-8.6 7.6,-7.6 8.4,-3.6 5.4,-0.2 0.8,-1.6'],
    4: [10.4, '6.6,-15.8 3.8,-10 0.8,-5 0.8,-5 5,-5.2 9.4,-5.2;7.2,-9.6 7,-4 6.8,0.4'],
    5: [9.8, '8.2,-15.8 5,-15.9 2.4,-15.6 2.4,-15.6 1.8,-9 1.8,-9 5.2,-9.8 8.2,-7.6 8,-3 4.8,0 0.8,-1.4'],
    6: [10, '7.4,-15.6 3.8,-12.4 1.4,-7.2 1.8,-2 4.8,0 7.8,-2 8,-6 5.4,-8.4 2.4,-7 1.5,-4.6'],
    7: [9.4, '0.6,-15.4 4.6,-15.8 8.6,-15.7 8.6,-15.7 5.6,-8 3,0.2'],
    8: [10, '7.6,-13.6 4.8,-15.8 2,-13.6 3,-10 6.2,-7.4 8,-4 6.2,-0.6 3,-0.2 1.2,-3.4 3,-7.2 6.4,-10.2 7.8,-13.2'],
    9: [10, '8,-11.6 6.4,-15 3,-15 1.2,-11.6 2.8,-8.2 6,-8.6 8.2,-12.4 8.2,-12.4 7.8,-6 6.2,0.2'],
    '.': [4.2, '1.5,-0.9 1.8,-0.3'], ',': [4.4, '1.8,-1 1.9,0.6 0.4,3.6'], ':': [4, '1.6,-8 1.9,-7.4;1.4,-1.2 1.7,-0.6'], ';': [4.4, '1.7,-8 2,-7.4;1.8,-1 1.9,0.6 0.4,3.6'],
    '!': [4.6, '2,-16 1.8,-10 1.6,-5;1.4,-0.9 1.7,-0.3'], '?': [8.8, '1,-13 3.2,-15.9 6.8,-14.8 6.8,-11.4 4,-8.4 3.4,-5;3.1,-0.9 3.4,-0.3'],
    "'": [3.2, '1.8,-18 1.4,-15.4 0.9,-14'], '"': [6, '1.8,-18 1.4,-15.4 1,-14;4.6,-18 4.2,-15.4 3.8,-14'],
    '-': [7.6, '0.6,-5.8 3.4,-6 6.4,-5.8'], '\u2212': [11.4, '0.4,-6.2 5,-6.5 9.8,-6.3'], '+': [11.4, '0.4,-6.2 5,-6.5 9.8,-6.3;5.1,-11.2 5,-6.4 4.9,-1.6'],
    '=': [11.6, '0,-8.6 5,-9 10,-8.8;0.2,-4 5,-4.4 10.2,-4'], '/': [8, '7.4,-18 4,-8 0.4,2.4'], '|': [4.4, '2,-19 1.8,-8 1.7,3.6'],
    '(': [5.6, '4.6,-19 1.6,-13 0.9,-6 2,0 4.8,4.4'], ')': [5.8, '0.6,-19 3.6,-13 4.2,-6 3,0 0.2,4.4'],
    '[': [5.8, '5,-18.6 1.4,-18.4 1.4,-18.4 1.2,-8 1,3.4 1,3.4 4.6,3.2'], ']': [5.8, '0.4,-18.6 4,-18.4 4,-18.4 3.8,-8 3.6,3.4 3.6,3.4 0,3.2'],
    '{': [6.4, '5.4,-18.8 3,-17 3.2,-11 0.8,-7.6 0.8,-7.6 3,-4 2.6,2 5,3.8'], '}': [6.4, '0.6,-18.8 3,-17 2.8,-11 5.2,-7.6 5.2,-7.6 3,-4 3.4,2 1,3.8'],
    '<': [11, '9.4,-11 5,-8.6 0.8,-6.2 0.8,-6.2 5,-4 9.6,-1.6'], '>': [11, '0.8,-11 5.2,-8.6 9.4,-6.2 9.4,-6.2 5.2,-4 0.6,-1.6'],
    '\u2264': [11, '9.4,-13 5,-10.6 0.8,-8.4 0.8,-8.4 5,-6 9.6,-3.8;0.8,-0.6 5,-0.9 9.6,-0.6'], '\u2265': [11, '0.8,-13 5.2,-10.6 9.4,-8.4 9.4,-8.4 5.2,-6 0.6,-3.8;0.8,-0.6 5,-0.9 9.6,-0.6'],
    '\u2260': [11.6, '0,-8.6 5,-9 10,-8.8;0.2,-4 5,-4.4 10.2,-4;7.8,-13 5,-6.4 2.4,0.2'], '\u2248': [11.4, '0.4,-8 3,-10 6.6,-7.8 9.8,-9.6;0.4,-3.4 3,-5.4 6.6,-3.2 9.8,-5'], '~': [11.4, '0.4,-5.6 3,-7.6 6.6,-5.4 9.8,-7.2'],
    '\u00b1': [11.4, '0.4,-8.2 5,-8.5 9.8,-8.3;5.1,-13.2 5,-8.4 4.9,-3.6;0.6,-0.4 5,-0.6 9.6,-0.4'], '\u00d7': [10, '1,-10.4 5,-6.4 8.8,-2.2;8.6,-10.6 4.8,-6.2 0.8,-2'], '\u00f7': [11, '0.4,-6.2 5,-6.5 9.4,-6.3;4.8,-11 5.1,-10.5;4.8,-1.8 5.1,-1.3'],
    '\u00b7': [4.6, '1.6,-6.6 2,-6.1'], '*': [7, '3.4,-13.4 3.4,-7.6;0.8,-12 6,-9;6,-12 0.8,-9'], '%': [12, '10,-15.6 5.4,-8 1,0;3.4,-15 1.2,-13 2.4,-10.4 4.8,-12 3.4,-15;8.8,-5.4 6.8,-3 8,-0.4 10.4,-2.2 8.8,-5.4'],
    '\u00b0': [5.6, '2.6,-17.6 0.8,-15.8 2.4,-13.8 4.4,-15.6 2.6,-17.6'], '\u2032': [3.2, '2.4,-18 1.6,-15.4 0.9,-13.6'],
    '\u2192': [20, '0,-6 8,-6.5 17,-6;12.6,-10 17.2,-6 17.2,-6 13,-1.8'], '\u2190': [20, '17,-6 9,-6.5 0.4,-6;4.6,-10 0.2,-6 0.2,-6 4.6,-1.8'], '\u21d2': [20, '0,-8.2 7,-8.6 14.4,-8.3;0,-3.6 7,-4 14.4,-3.7;11.6,-12 17.2,-6 17.2,-6 12,0'],
    '\u2194': [20, '0.4,-6 8,-6.4 17,-6;4.4,-9.8 0.2,-6 0.2,-6 4.4,-2;13,-10 17.2,-6 17.2,-6 13,-1.8'], '\u2191': [9, '4.2,4 4.2,-6 4.2,-15;0.6,-10.6 4.2,-15.4 4.2,-15.4 7.8,-10.6'], '\u2193': [9, '4.2,-15 4.2,-6 4.2,3.6;0.6,-0.6 4.2,4 4.2,4 7.8,-0.6'],
    '\u222b': [8.6, '8.4,-20 6.6,-22 4.8,-19.4 4.2,-9 3.6,1.6 2.2,5 0,3.6'], '\u2211': [12.4, '9.8,-13.4 9.6,-16 9.6,-16 5,-15.8 0.8,-15.8 0.8,-15.8 3.6,-12 6.2,-8.2 6.2,-8.2 3.4,-4 0.4,0 0.4,0 5,-0.2 10.2,-0.4 10.2,-0.4 10.8,-2.8'],
    '\u220f': [13, '0.4,-15.8 6,-16.2 12,-16;2.8,-16 2.6,-8 2.4,0;9.8,-16 9.6,-8 9.6,0'], '\u221a': [11, '0,-6 1.8,-7 1.8,-7 4.4,0 4.4,0 6.4,-10 8.6,-18.6 8.6,-18.6 11,-18.8'],
    '\u0394': [12.8, '5.8,-15.6 3,-7.6 0,-0.2 0,-0.2 5.6,-0.2 11.4,-0.4 11.4,-0.4 8.6,-8 5.6,-15.8'], '\u2207': [12.8, '0.2,-15.6 5.6,-15.9 11.6,-15.7 11.6,-15.7 8.6,-8 5.8,0 5.8,0 3,-8 0.2,-15.6'],
    '\u2202': [10, '2,-13.6 4.8,-16.2 7.8,-13.2 8.2,-7 6,-1 3,-0.2 1,-3 2.4,-7.6 5.6,-9 8,-7'], '\u221e': [15, '7.2,-5 4.2,-8.6 1.4,-7.2 1,-3.6 3.6,-1.8 7.2,-5 10.4,-8.6 13.2,-7 13.4,-3.6 10.6,-1.8 7.2,-5'],
    '\u2208': [10.4, '9,-11.6 4.6,-11.2 1.2,-7.8 1.2,-4.4 4.6,-1 9,-0.8;1.2,-6.2 5,-6.4 8.4,-6.2'], '\u2229': [11, '1,0 1.2,-7 3,-10.8 7,-10.8 9,-7 9.2,0'], '\u222a': [11, '1,-11 1.2,-4 3,-0.4 7,-0.4 9,-4 9.2,-11'],
    '\u2282': [10.8, '9.4,-11 4.6,-10.8 1.2,-8 1.2,-4 4.6,-1 9.4,-0.8'], '\u2200': [11.4, '0.6,-16 3,-8 5.4,0 5.4,0 8,-8 10.8,-16.2;2.6,-9.8 5.4,-10 8.6,-9.8'], '\u2203': [10.4, '1.2,-16 5,-16 8.6,-15.6 8.6,-15.6 8.8,-8 8.8,-0.2 8.8,-0.2 5,-0.2 1,-0.6;8.6,-8.4 5.4,-8.8 2.4,-8.7'],
    '\u2227': [10.6, '0.8,-0.6 5,-10.6 5,-10.6 9.4,-0.6'], '\u2228': [10.6, '0.8,-10.6 5,-0.6 5,-0.6 9.4,-10.6'], '\u00ac': [10.6, '0.6,-7.6 5,-7.8 9,-7.6 9,-7.6 8.8,-3'], '\u2205': [11.6, O6 + ';9.6,-17.4 5,-8 0.6,1.4'],
    '\u03b1': [11.2, '9.8,-9.6 7.6,-4 4.6,-0.2 1.6,-1.6 1,-5.6 3,-9.4 5.8,-8.8 7.8,-3 10.2,-0.2'], '\u03b2': [10.2, '0.6,6 1.4,-4 2.4,-14 5.4,-17.8 8,-15.4 6.6,-11 3.6,-9.6 3.6,-9.6 7.8,-8.4 8.4,-4 5.6,-0.4 1.8,-1.6'],
    '\u03b3': [9.8, '0.4,-8.4 2.4,-9.8 4.4,-5 5,2 3.8,5.6 2.8,3 5.6,-3.4 8.8,-9.8'], '\u03b4': [9.6, '8,-16.2 5,-18 2.8,-15.6 5.4,-11.6 8.2,-7 7.4,-1.8 4.2,0 1.2,-2.6 1.6,-7 5.4,-9.8'],
    '\u03b5': [8.6, '7.4,-8.6 4.4,-10 1.8,-8.2 4.6,-5.4 4.6,-5.4 1.2,-3.6 2.4,-0.4 7.6,-1.2'], '\u03b6': [8.6, '1.6,-17.4 7.4,-17.6 7.4,-17.6 2,-10 1.2,-3.6 4.6,-0.6 7,1.6 4.8,4.6'], '\u03b7': [10, '0.4,-8.6 2,-9.6 1.8,0 1.8,0 2.6,-6 5.4,-9.6 7.8,-8 7.6,-2 7.4,5.6'],
    '\u03b8': [9.8, '5,-17 1.8,-13 1,-7 2.6,-1 5,0 7.8,-4 8.4,-10 7,-15.6 4.8,-17;1.2,-8.4 4.6,-8.8 8.2,-8.6'], '\u03ba': [9.4, '1.6,-9.8 1.2,-4 1,0;8,-9.6 4.6,-6.4 1.4,-5 1.4,-5 4.8,-2.8 8.4,0'], '\u03bb': [10, '0.8,-16.6 3,-17 5,-10 7.4,-1.4 9.4,-0.6;4.6,-10.6 2.6,-5 0.4,0'],
    '\u03bc': [10.8, '1.6,-9.8 1.2,-2 0.4,6;1.2,-3 3,-0.4 5.6,-1.2 7.8,-5 8.2,-9.8 8.2,-9.8 8,-3 8.6,-0.6 10.2,-0.6'], '\u03bd': [9.4, '0.8,-9.8 2.4,-4.6 4,-0.2 4,-0.2 6.8,-4.6 8,-9.8'], '\u03be': [8.8, '1.6,-17.4 7,-17.4 3,-14.4 4,-10.6 7,-10.4 2,-8.4 1.4,-4 4.6,-1.4 7.4,1.4 5,4.6'],
    '\u03c0': [11.6, '0.4,-8.4 3,-9.8 7,-9.6 10.6,-9.8;3.6,-9.6 3.2,-4 2,0;7.4,-9.6 7.2,-3 8.4,-0.4 10,-0.8'], '\u03c1': [10, '0.4,6.4 1.4,-4 4,-9.4 7.4,-9 8.6,-5 6.4,-0.8 3.2,-0.4 1.2,-3'], '\u03c3': [11, '10.4,-9.8 5.4,-9.8 2,-7.8 0.9,-4 3,-0.4 6.4,-1 8,-5 6.8,-8.8 4.6,-9.8'],
    '\u03c4': [9.4, '0.4,-8.4 2.8,-9.8 6,-9.6 9,-9.8;5,-9.6 4.6,-4 5.4,-0.6 7.4,-0.8'], '\u03c6': [11.6, '4,-9.6 1.4,-7 1.4,-2.6 4.8,-0.2 8.8,-1.8 10,-6.4 7.6,-9.8 5.6,-7.6 5.2,-1 4.4,6.4'], '\u03c7': [10, '0.6,-9 2.6,-9.6 5,-3 7.6,5 9.6,5.4;9.2,-9.6 4.8,-2 0.4,5.8'],
    '\u03c8': [12, '1,-9.6 1.4,-4 3.4,-0.6 7.4,-1 9.8,-5 10.4,-9.8;6.6,-15 5.6,-4 4.6,6.4'], '\u03c9': [13, '2.6,-9.4 0.9,-5.4 2,-0.6 4.4,-0.8 6.2,-5.6 6.2,-5.6 7,-0.8 9.6,-0.6 11.6,-4.6 10.4,-9.6'],
    '\u0393': [9.6, '1,0 1.4,-8 1.6,-15.8 1.6,-15.8 5,-16 9,-15.8'], '\u0398': [13.2, CO + ';3.4,-8 6.4,-8.3 9.4,-8.1'], '\u039b': [12, '0,0 3.4,-9 6,-16.4 6,-16.4 8.6,-8 11,0'], '\u03a0': [13, '0.4,-15.8 6,-16.2 12,-16;2.8,-16 2.6,-8 2.4,0;9.8,-16 9.6,-8 9.6,0'],
    '\u03a6': [13.4, '6.4,-13 1.8,-11 1,-7 3.4,-3.4 7.4,-3 11.4,-5.6 11.4,-10 8.6,-12.8 5.4,-13;6.6,-16.6 6.4,-8 6.2,0.4'], '\u03a8': [13.4, '1,-15.6 1.6,-9.6 4,-6 8.6,-6 11.4,-10 11.8,-15.8;6.6,-16.4 6.4,-8 6.2,0'], '\u03a9': [13.4, '0.6,-0.2 4,-0.4 4,-0.4 1.4,-5.4 2.2,-12 6.4,-15.6 10.6,-12.4 11.4,-6 8.6,-0.4 8.6,-0.4 12.2,-0.4'],
  };
  const KALAM = new Map(Object.entries({ 145: '\u0027', 154: '\u00b9', 213: '`', 219: '\u00b4', 228: ',', 234: '\u013a\u013c', 237: '.\u00b7\u2022', 238: 'i\u00ec\u00ed\u00ee\u00ef\u012b\u012f', 245: 'l', 246: ':', 252: '\u00b8', 254: 'j', 260: '\u0131', 273: '\u00a8', 286: '\u2019', 287: '\u2018', 306: ';', 308: '\u00b2', 310: 'I\u00cc\u00cd\u00ce\u00cf\u012a\u012e\u0130', 311: '\u00b3', 314: '1', 318: '\u0155\u0159', 326: '\u0157', 331: '"r', 339: '\u00b0', 354: '/\u00a1', 357: '*', 362: '\u0142', 364: '\u0163', 365: '\u00af', 368: '|', 369: '\u00a6', 371: '!', 376: 'f', 380: '\u00bf', 387: 't', 421: '{', 422: '^v', 426: 's\u015b\u015f\u0161', 427: 'x', 432: '\u0165\u017a\u017c\u017e', 438: '\u00e8\u00e9\u00ea\u00eb\u0113\u0117\u0119\u011b', 440: 'z', 445: 'c', 447: '\u00e7\u0107\u010d', 448: '\u013e', 450: ']e', 452: '\u00ba\u00f0\u00f2\u00f3\u00f4\u00f5\u00f6\u014d\u0151', 453: '[o', 457: '\u00f8', 459: '-', 461: '7', 464: '\u00a7', 468: 'J', 469: 'aky\u00fd\u00ff', 471: '\u011f\u0123', 472: '\u00e0\u00e1\u00e2\u00e3\u00e4\u00e5\u0101\u0103\u0105', 474: 'q\u00aa', 475: 'g', 478: 'p', 479: '\u00f9\u00fa\u00fb\u00fc\u016b\u016f\u0171\u0173', 481: 'u', 482: '\u00a2', 485: '(', 487: '\u201d', 488: '9\u00d7', 491: '\u201c', 495: '\u0137', 496: '\u00ac', 499: 'd', 500: '0', 503: '\u00de', 504: ')', 508: '\u0111', 514: '\u0141', 518: '?', 521: '\u00b6\u0162\u0164', 523: 'F', 525: 'b', 526: '\u00fe\u015a\u0160', 531: 'S', 532: 'V\u00f1\u0144\u0146\u0148', 533: 'n', 534: '$', 535: 'T', 536: 'h', 537: '5', 538: '}', 539: '<\u015e', 543: 'P', 546: 'L\u0139\u013b\u013d', 551: '4', 553: '\u20ac', 556: '6', 561: '>', 563: '\u00a5', 571: '3', 575: 'Y\u00b5\u00dd\u0154\u0156\u0158\u0178', 579: '\u0172', 581: '2', 584: 'R', 585: 'E\u00c8\u00c9\u00ca\u00cb\u00df\u0112\u0116\u0118\u011a', 589: '\u00ae', 591: 'K', 592: '\u00d9\u00da\u00db\u00dc\u016a\u016e\u0170', 594: '~', 598: 'U', 599: 'C', 600: '+\u005c\u00a4\u00b1\u00f7', 602: '8\u0136', 603: '\u00c7', 608: 'A_\u00c0\u00c1\u00c2\u00c3\u00c4\u00c5\u0100\u0102\u0104', 610: '\u2013', 611: 'G\u011e\u0122', 613: 'O\u00d2\u00d3\u00d4\u00d5\u00d6\u00d8\u014c\u0150', 619: '\u00d0', 620: 'Z\u0179\u017b\u017d', 624: 'X', 625: '\u0110', 631: '=', 637: 'B', 641: 'Q', 645: 'D\u010e', 656: '#', 657: '\u00a3\u00ab', 666: '\u2026', 670: 'H', 673: 'w', 677: 'N\u00d1\u0143\u0145\u0147', 685: '\u0106', 692: '\u010c', 704: '&', 708: '\u00a9', 732: '\u010f', 743: '\u00e6', 782: 'W', 783: '\u00bc', 787: '\u00bd', 789: 'M', 796: 'm', 831: '\u00c6', 833: '\u00bb', 876: '\u00be', 890: '%', 906: '\u0153', 917: '\u2014', 940: '\u0152', 965: '@' }).flatMap(([w, s]) => [...s].map(ch => [ch, w / 1000])));   // advance widths, in em
  const EM = 18.5, FAMILY = '"Kalam UI","WenKai UI",cursive';   // the size that gives Kalam the x-height of the strokes
  const SAME = { '\u03a3': '\u2211', '\u00b5': '\u03bc', '\u2217': '*', '\u22c5': '\u00b7', '\u2013': '-', '\u2014': '-', '\u2019': "'", '\u2018': "'", '\u201c': '"', '\u201d': '"', '\u03d5': '\u03c6', '\u03f5': '\u03b5', '\u2206': '\u0394', '\u21a6': '\u2192', '\u27f9': '\u21d2', '\u2286': '\u2282', '\u223c': '~', '\u2261': '=' };
  const MORE = { '\u2026': '...', '\u00bd': '1/2', '\u00bc': '1/4', '\u00be': '3/4', '\u00b2': '^2', '\u00b3': '^3', '\u00b9': '^1', '\u2070': '^0', '\u207f': '^n', '\u2080': '_0', '\u2081': '_1', '\u2082': '_2', '\u2099': '_n', '\u1d62': '_i', '\u209c': '_t' };
  const HAT = '2,-13 4.8,-16 4.8,-16 7.6,-13.2', INK = '#2B2925', SLATE = '#3F6283', LIVE = '#C2593F';

  function clean(text) {   // to signs that have glyphs, where there is one
    let s = ''; for (const ch of String(text).replace(/\\\$/g, '$')) s += SAME[ch] || MORE[ch] || ch;
    return s.replace(/([_^])((\w)\3+)/g, '$1{$2}').normalize('NFC').replace(/[\u00c0-\u024f\u1e00-\u1eff]/g, c => (KALAM.has(c) ? c : c.normalize('NFD'))).replace(/(?!\u0302)[\u0300-\u036f]/g, '').replace(/\s+/g, ' ');
  }
  function random(seed) {
    let s = seed | 0;
    return () => { s = (s + 0x6D2B79F5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  const f = v => v.toFixed(1);
  function spline(p) {   // Catmull-Rom; a repeated point makes a corner
    const out = [];
    for (let i = 0; i < p.length - 1; i++) {
      const a = p[i - 1] || p[i], b = p[i], c = p[i + 1], d = p[i + 2] || c, len = Math.hypot(c[0] - b[0], c[1] - b[1]); if (len < 1e-6) continue;
      const n = Math.max(3, Math.ceil(len / 2));
      for (let k = 0; k < n; k++) { const t = k / n, t2 = t * t, t3 = t2 * t;
        out.push([0, 1].map(m => .5 * (2 * b[m] + (c[m] - a[m]) * t + (2 * a[m] - 5 * b[m] + 4 * c[m] - d[m]) * t2 + (3 * b[m] - a[m] - 3 * c[m] + d[m]) * t3))); }
    }
    out.push(p[p.length - 1]); return out;
  }
  function create(seed) {   // one pen; its parts collect in `out`
    const rnd = random(seed || 1), j = a => (rnd() * 2 - 1) * a, out = [];
    function pen(pts, o) {
      if (o.raw) { out.push({ d: 'M' + pts.map(v => f(v[0]) + ' ' + f(v[1])).join('L'), c: o.c, w: o.w }); return; }
      const q = spline(pts), n = q.length, L = [], R = [], ph = rnd() * 6, acc = [0]; let len = 0;
      for (let i = 1; i < n; i++) acc.push(len += Math.hypot(q[i][0] - q[i - 1][0], q[i][1] - q[i - 1][1]));
      for (let i = 0; i < n; i++) {
        const a = q[Math.max(0, i - 1)], b = q[Math.min(n - 1, i + 1)], dx = b[0] - a[0], dy = b[1] - a[1], m = Math.hypot(dx, dy) || 1, s = acc[i];
        const w = o.w / 2 * (o.flat ? 1 : Math.min(1, .72 + s / 14) * Math.min(1, .5 + (len - s) / 16)) * (1 + (o.flat ? 0 : .13 * Math.sin(s / 17 + ph) + .1 * dy / m));
        L.push([q[i][0] - dy / m * w, q[i][1] + dx / m * w]); R.push([q[i][0] + dy / m * w, q[i][1] - dx / m * w]);
      }
      const r = f(o.w * .5), P = a => a.map(v => f(v[0]) + ' ' + f(v[1])).join('L');
      out.push({ d: 'M' + P(L) + 'A' + r + ' ' + r + ' 0 0 0 ' + P([R[n - 1]]) + 'L' + P(R.reverse()) + 'A' + r + ' ' + r + ' 0 0 0 ' + P([L[0]]) + 'Z', c: o.c });
    }
    function glyph(ch, x, y, s, o) {
      const g = G[ch], a = KALAM.get(ch);
      if (a !== undefined) { out.push({ t: ch, x, y, s: EM * s, c: o.c }); if (o.hat) pen(HAT.split(' ').map(t => { const [u, v] = t.split(',').map(Number); return [x + (u - 4.8) * s + a * EM * s / 2 + 1.2 * s, y + (v - (/[A-Zbdfhklt]/.test(ch) ? 5 : 0)) * s]; }), { w: o.w * .8, c: o.c, slant: 0 }); return a * EM * s; }
      if (!g) { const full = /[\u2e80-\u9fff\uac00-\ud7af\uff00-\uffef]/.test(ch), size = full ? 17 : 16.5; out.push({ t: ch, x, y, s: size * s, c: o.c }); return (full ? 17 : 10) * s; }   // full signs are one em wide
      const rot = j(.028), k = s * (1 + j(.035)), by = y + j(.5) * s, c = Math.cos(rot), sn = Math.sin(rot);
      for (const st of (ch === 'o' && o.hat ? g[1] + ';' + HAT : g[1]).split(';')) {
        let prev = null, pj = null;
        const pts = st.split(' ').map(t => { let [a, b] = t.split(',').map(Number); if (prev !== t) pj = [j(.26), j(.26)]; prev = t; a += pj[0]; b += pj[1]; a -= b * o.slant; return [x + (a * c - b * sn) * k, by + (a * sn + b * c) * k]; });
        const dot = pts.length === 2 && Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) < 2 * k;
        pen(pts, { w: o.w * (s < o.s ? .86 : 1) * (dot ? 1.35 : 1), c: o.c, flat: dot });
      }
      return g[0] * s;
    }
    function run(text, x, y, s, o) {   // "B_t^2", "f_{xx}", "e^{-x_0}": scripts share the base sign's right edge
      let anchor = x, tall = false, i = 0; const small = s < o.s * .5;
      while (i < text.length) {
        const ch = text[i];
        if ((ch === '_' || ch === '^') && i + 1 < text.length) {
          let body; if (text[i + 1] === '{') { let d = 1, e = i + 2; while (e < text.length && d) { if (text[e] === '{') d++; else if (text[e] === '}') d--; e++; } body = text.slice(i + 2, d ? e : e - 1); i = e; } else { body = text[i + 1]; i += 2; }
          const sx = anchor + (ch === '^' ? 1.6 : tall ? -3 : .2) * s, sy = y + (ch === '_' ? (tall ? 7 : 4.6) : (tall ? -17 : -9.6)) * s;
          x = Math.max(x, run(body, sx, sy, small ? s : s * .62, o) + .8 * s); continue;
        }
        if (ch === ' ') { x += 5.6 * s; i++; continue; }
        const hat = text[i + 1] === '\u0302'; x += glyph(ch, x, y, s, hat ? { ...o, hat } : o) + (s < o.s ? .3 * o.s : (o.track || 0) * s); anchor = x; tall = ch === '\u222b'; i += hat ? 2 : 1;
      }
      return x;
    }
    const write = (text, x, y, o) => run(clean(text), x, y, o.s, o);
    function arrow(pts, o, head) {
      pen(pts, o); const h0 = head || 11, n = pts.length, [x, y] = pts[n - 1], [u, v] = pts[n - 2], t = Math.atan2(y - v, x - u), h = d => [x - h0 * Math.cos(t + d), y - h0 * Math.sin(t + d)];
      pen([h(.52), [x, y], [x, y], h(-.46)], o);
    }
    return { out, pen, write, arrow };
  }
  const T = (s, w, c) => ({ s: s || 2.05, w: w || 1.95, slant: .2, c: c || SLATE, track: .1 });
  const width = (text, o) => create(1).write(text, 0, 0, o || T());
  function wrap(text, most, o) {   // rows no wider than `most`, and about as long as each other: no last word alone; a formula is not cut inside
    const words = clean(text).trim().split(' '), into = m => { const rows = []; let row = ''; for (const word of words) { const next = row ? row + ' ' + word : word; if (row && width(next, o) > m) { rows.push(row); row = word; } else row = next; } if (row) rows.push(row); return rows; };
    let best = into(most); if (best.length < 2 || best.some(r => width(r, o) > most)) return best;
    for (let m = most * .95; m > most * .4; m -= most * .05) { const r = into(m); if (r.length > best.length) break; best = r; } return best;
  }

  /* Where the words of a drawing go. Every label brings the places it would like, best first; it gets the one that covers the fewest other
     labels, lines and points and stays inside `area`. A place away from its point is tied to it by a thin line. */
  function placer(area, labels) {
    const ink = [];   // ink: points along everything that is drawn
    const boxAt = (text, x, y, t) => [x - 2, y - 17 * t.s, x + width(text, t) + 2, y + 6 * t.s];   // y: the baseline
    const over = (a, b, gap) => Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]) + gap) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]) + gap);
    return {
      line(pts) { for (let i = 0; i < pts.length; i++) { const [x, y] = pts[i], l = pts[i - 1]; if (l) { const n = Math.floor(Math.hypot(x - l[0], y - l[1]) / 4); for (let k = 1; k < n; k++) ink.push([l[0] + (x - l[0]) * k / n, l[1] + (y - l[1]) * k / n]); } ink.push([x, y]); } },
      solid(b) { labels.push({ text: '', box: b }); },
      find(text, t, places) {   // places: [[x, baseline, anchor?], ...]
        let best = null, cost = Infinity;
        places.forEach(([x, y, to], i) => {
          const b = boxAt(text, x, y, t), out = Math.max(0, area[0] - b[0]) + Math.max(0, b[2] - area[2]) + Math.max(0, area[1] - b[1]) + Math.max(0, b[3] - area[3]);
          let c = i * 1.5 + out * 60; for (const l of labels) { const v = over(b, l.box, 3); if (v) c += 400 + v * 4; } if (c < cost) for (const q of ink) if (q[0] > b[0] && q[0] < b[2] && q[1] > b[1] + 2 && q[1] < b[3] - 1) c += 9;
          if (c < cost) { cost = c; best = { x, y, box: b, to }; }
        });
        labels.push({ text, box: best.box }); return best;
      },
    };
  }
  function named(p, put, text, t, places) {   // writes it, with its thin line when it had to go further off
    const at = put.find(text, t, places); p.write(text, at.x, at.y, t); if (!at.to) return; const [x, y] = at.to, b = at.box, q = [Math.max(b[0], Math.min(b[2], x)), Math.max(b[1] + 3, Math.min(b[3], y))], d = Math.hypot(x - q[0], y - q[1]); if (d < 16) return;
    const k = 3 / d, line = [[q[0] + (x - q[0]) * k, q[1] + (y - q[1]) * k], [x - (x - q[0]) * k, y - (y - q[1]) * k]]; p.pen(line, { w: .9, c: t.c, raw: 1 }); put.line(line);
  }
  const around = (x, y, w, r = 8) => [[x + r, y + 5], [x + r, y - r], [x + r, y + r + 12], [x - w / 2, y - r - 5], [x - w / 2, y + r + 17], [x - r - w, y + 5], [x - r - w, y - r], [x - r - w, y + r + 12], [x + r + 14, y - 26], [x - r - 14 - w, y - 26], [x + r + 14, y + 34], [x - r - 14 - w, y + 34]].map(q => [...q, [x, y]]);

  /* A plot from the checked spec. box = {x, y, w, h}; core = board_core.js (it works out the numbers). No frame, no title.
     o: {bare: no words, w, labels: a list that gets each label and its box} */
  function plot(spec, box, core, seed, o) {
    o = o || {}; const p = create(seed), { x, y, w, h } = box, t = T(1, o.w || 1.35), axis = { w: (o.w || 1.4), c: SLATE }, k = (o.w || 1.4) / 1.4, colour = { solid: SLATE, dashed: INK, faint: '#A49D93' }, put = placer([x - 28, y - 14, x + w + 98, y + h + 28], o.labels || []);
    if (spec.kind === 'diagram') {
      const at = new Map(), S = T(1.25, 1.5 * k);
      for (const n of spec.nodes) { const cx = x + 26 + n.x * (w - 52), cy = y + 22 + n.y * (h - 44), tw = n.label ? width(n.label, S) : 0, r = n.shape === 'dot' ? 3 : n.shape === 'none' ? 12 : 17; at.set(n.id, { cx, cy, tw, rx: n.shape === 'dot' ? 3 : Math.max(r, tw / 2 + 10), ry: r, n }); }
      for (const q of at.values()) put.solid([q.cx - q.rx, q.cy - q.ry, q.cx + q.rx, q.cy + q.ry]); const later = [];
      for (const e of spec.edges) {
        const a = at.get(e.from), b = at.get(e.to); if (!a || !b || a === b) continue;
        const dx = b.cx - a.cx, dy = b.cy - a.cy, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len, off = q => 1 / Math.max(Math.abs(ux) / (q.rx + 6), Math.abs(uy) / (q.ry + 6));
        const s = [a.cx + ux * off(a), a.cy + uy * off(a)], g = [b.cx - ux * off(b), b.cy - uy * off(b)], m = [(s[0] + g[0]) / 2 - uy * 4, (s[1] + g[1]) / 2 + ux * 4];
        if (e.arrow) p.arrow([s, m, g], axis, 9); else p.pen([s, m, g], axis);
        put.line([s, m, g]); if (e.label) { const lw = width(e.label, t), flat = Math.abs(ux) > .7; later.push([e.label, [.5, .35, .65, .2, .8].flatMap(k => { const px = s[0] + (g[0] - s[0]) * k, py = s[1] + (g[1] - s[1]) * k, to = [px, py]; return flat ? [[px - lw / 2, py - 10, to], [px - lw / 2, py + 23, to], [px - lw / 2, py - 24, to], [px - lw / 2, py + 37, to]] : [[px + 10, py + 5, to], [px - 10 - lw, py + 5, to], [px + 24, py + 5, to], [px - 24 - lw, py + 5, to]]; })]); }
      }
      for (const [text, places] of later) named(p, put, text, t, places);
      for (const q of at.values()) {
        if (q.n.shape === 'dot') p.pen([[q.cx, q.cy], [q.cx + .6, q.cy + .4]], { w: 6, c: SLATE, flat: 1 });
        if (q.n.shape === 'circle') { const c = []; for (let i = 0; i <= 17; i++) { const u = -2 + i / 16 * 2 * Math.PI; c.push([q.cx + q.rx * Math.cos(u), q.cy + q.ry * Math.sin(u)]); } p.pen(c, axis); }
        if (q.n.shape === 'box') { const [a, b, c, d] = [q.cx - q.rx, q.cy - q.ry, q.cx + q.rx, q.cy + q.ry]; p.pen([[a, b], [c, b], [c, b], [c, d], [c, d], [a, d], [a, d], [a, b]], axis); }
        if (q.n.label && q.n.shape === 'dot') named(p, put, q.n.label, S, around(q.cx, q.cy, q.tw)); else if (q.n.label) p.write(q.n.label, q.cx - q.tw / 2, q.cy + 6, S);
      }
      return p.out;
    }
    const all = core.series(spec, seed), [x0, x1] = spec.x, ys = all.flatMap(s => s.pts.map(q => q[1])).filter(Number.isFinite).sort((a, b) => a - b);
    let lo = ys.length ? ys[0] : 0, hi = ys.length ? ys[ys.length - 1] : 1;
    if (spec.y) [lo, hi] = spec.y; else {
      const a = ys[Math.floor(ys.length * .04)] || 0, b = ys[Math.floor(ys.length * .96)] || 0, r = b - a;   // a pole must not flatten the rest
      if (r > 0 && hi > b + 3 * r) hi = b + .6 * r; if (r > 0 && lo < a - 3 * r) lo = a - .6 * r;
      if (lo > 0 && lo < (hi - lo) * .8) lo = 0; if (hi < 0 && -hi < (hi - lo) * .8) hi = 0;
      if (hi - lo < 1e-9) { lo -= 1; hi += 1; } const pad = (hi - lo) * .06; lo -= pad; hi += pad;
    }
    const X = v => x + (v - x0) / (x1 - x0) * w, Y = v => y + h * (hi - v) / (hi - lo), clampY = v => Math.max(y - 4, Math.min(y + h + 4, v));
    const ax = x0 <= 0 && x1 >= 0 ? X(0) : x, ay = lo <= 0 && hi >= 0 ? Y(0) : y + h;
    for (const s of [...all].sort((a, b) => ['faint', 'dashed', 'solid'].indexOf(a.style) - ['faint', 'dashed', 'solid'].indexOf(b.style))) {
      const line = { w: (s.style === 'solid' ? 2.3 : s.style === 'dashed' ? 1.4 : 1.1) * k, c: colour[s.style], raw: 1 };
      if (s.dots) { for (const q of s.pts) { const a = X(q[0]), b = Y(q[1]); p.pen([[a, b], [a + .6, b + .4]], { w: 5.5 * k, c: line.c, flat: 1 }); for (const [u, v] of [[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]]) put.line([[a + u, b + v]]); } continue; }
      for (const part of core.pieces(s.pts, lo, hi)) { const q = part.map(v => [X(v[0]), Y(v[1])]); put.line(q); if (s.style === 'dashed') for (const d of core.dashes(q, 8, 6)) p.pen(d, line); else if (q.length > 1) p.pen(q, line); }
    }
    p.pen([[ax, y - 2], [ax + 1, y + h * .5], [ax, y + h]], axis); p.pen([[x - 4, ay], [x + w / 2, ay + .8], [x + w + 14, ay]], axis);
    if (o.bare) return p.out;
    const right = x + w + 10, xl = spec.xlabel || 'x', xw = width(xl, t), yl = spec.ylabel, yw = yl ? width(yl, t) : 0; put.line([[ax, y - 2], [ax, y + h]]); put.line([[x - 4, ay], [x + w + 14, ay]]);
    if (ax === x && ay < y + h - 1) named(p, put, '0', t, [[x - 19, ay + 6], [x - 19, ay + 22]]);
    named(p, put, xl, t, [[x + w + 20, ay + 5], [x + w + 20, ay + 20], [x + w + 14 - xw, ay + 22], [x + w + 14 - xw, ay - 8]]);
    if (yl) named(p, put, yl, t, [[ax - 8 - yw, y + 8], [ax + 9, y + 4], [ax + 9, y + 18], [ax - yw / 2, y - 6], [ax - 8 - yw, y + 26]]);
    for (const s of [...all].sort((a, b) => (b.style === 'solid') - (a.style === 'solid'))) {   // a name stands at the end of its line, or beside it where there is room; the name of a point beside the point
      const pts = s.pts.filter(q => Number.isFinite(q[1]) && q[1] >= lo && q[1] <= hi).map(q => [X(q[0]), Y(q[1])]), last = pts[pts.length - 1]; if (!s.label || !last || (s.label === '0' && pts.every(q => Math.abs(q[1] - ay) < 2))) continue;   // the axis has its 0
      const o2 = { ...t, c: s.style === 'faint' ? '#6E6860' : colour[s.style] }, lw = width(s.label, t), places = [];
      if (s.dots || pts.length === 1) { for (const q of pts.slice(-6).reverse()) places.push(...around(q[0], q[1], lw)); named(p, put, s.label, o2, places); continue; }
      if (last[0] > x + w * .9) { const e = clampY(last[1]); for (const d of [0, -7, 7, -14, 14, -22, 22, -31, 31]) places.push([right, e + 6 + d, last]); }
      for (const f of [.85, .7, .55, .95, .4, .25, .1]) {   // above and below it, clear of the stretch of line the name spans
        const m = pts[Math.min(pts.length - 1, Math.floor(pts.length * f))], left = Math.max(x + 6, Math.min(x + w - lw, m[0] - lw / 2)), near = pts.filter(q => q[0] > left - 4 && q[0] < left + lw + 4).map(q => q[1]), up = near.length ? Math.min(...near) : m[1], low = near.length ? Math.max(...near) : m[1];
        places.push([left, up - 9, m], [left, low + 21, m], [m[0] - lw - 10, m[1] - 6, m], [m[0] + 10, m[1] + 18, m], [m[0] + 10, m[1] - 6, m], [m[0] - lw - 10, m[1] + 18, m]);
      }
      named(p, put, s.label, o2, places);
    }
    return p.out;
  }

  const api = { FAMILY, KALAM, create, clean, width, wrap, plot, T, S: (s, w) => ({ s: s || 2.5, w: w || 2.3, slant: .05, c: INK, track: .35 }), glyphs: G, INK, SLATE, LIVE };
  if (typeof window !== 'undefined') window.AnagnoHand = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
