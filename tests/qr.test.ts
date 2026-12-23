import {expect,test} from 'bun:test';
import {createHash} from 'node:crypto';
import {qr,qrPath} from '../web/qr';

// Reference values: each of these codes was read back to its exact text by an independent scanner
// library, and matches a second QR generator module for module.
const rows=(text:string)=>qr(text)!.map(row=>row.map(dark=>dark?'1':'0').join(''));
const digest=(text:string)=>createHash('sha256').update(rows(text).join('\n')).digest('hex');
const KEY='otpauth://totp/OpenTurn:admin%40example.test?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=OpenTurn';

test('the smallest code is drawn module for module',()=>{
 expect(rows('Q')).toEqual(['111111101111001111111','100000100101101000001','101110101101001011101','101110100000101011101',
  '101110100111101011101','100000101101101000001','111111101010101111111','000000000000100000000','101000110000000100101',
  '011110001101011101100','110110100111110111011','111011000101011101110','111001110011111111111','000000001100000000010',
  '111111101110001000101','100000100110100010010','101110100010001000111','101110100111011101100','101110101001110111011',
  '100000100111011101100','111111101111111111101']);
});
test('an authenticator setup link and the longest text keep their checked codes',()=>{
 expect(rows(KEY).length).toBe(41);
 expect(digest(KEY)).toBe('992177b2e1def421ca0f6020dd12da3b5371a83aa07c06cc49e648f3c4d477b6');
 expect(rows('x'.repeat(213)).length).toBe(57);
 expect(digest('x'.repeat(213))).toBe('f8a692e420006d88c10e55f6fb2f048c68ad07db0d7c3f134adf4ff3fc04aae2');
});
test('text that does not fit gives no code instead of a wrong one',()=>{
 expect(qr('x'.repeat(214))).toBeNull();
 expect(qrPath('x'.repeat(214))).toBeNull();
 expect(qr('é'.repeat(107))).toBeNull(); // 214 bytes: the limit counts bytes, not letters.
});
test('the drawing has one square per dark module inside a four-module quiet border',()=>{
 const drawn=qrPath('Q')!;
 expect(drawn.size).toBe(29);
 expect(drawn.path.match(/M/g)!.length).toBe(rows('Q').join('').replaceAll('0','').length);
 expect(drawn.path.startsWith('M4 4h1v1h-1z')).toBe(true);
});
