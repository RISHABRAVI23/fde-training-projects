const part1 = new Uint8Array([0x63, 0x61, 0x66, 0xc3]); // c a f + first half of é
const part2 = new Uint8Array([0xa9]);                   // second half of é

console.log(new TextDecoder().decode(part1) + new TextDecoder().decode(part2));

const decoder = new TextDecoder();
const a = decoder.decode(part1, { stream: true });
const b = decoder.decode(part2, { stream: true });
console.log(a.length, b.length);
console.log(a + b);