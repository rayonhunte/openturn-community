import test from 'node:test';
import assert from 'node:assert/strict';
import {browserTarget} from './browser-target.mjs';

for(const [input,expected] of [
 ['http://127.0.0.1:4318','http://127.0.0.1:4318'],
 ['http://127.0.0.1:4318/','http://127.0.0.1:4318'],
 ['http://LOCALHOST:4318/','http://localhost:4318'],
 ['http://localhost:4319','http://localhost:4319'],
])test(`accept and normalize supported test origin ${input}`,()=>{
 assert.equal(browserTarget(input),expected);
});

for(const input of [
 undefined,'','not-a-url','https://127.0.0.1:4318','http://[::1]:4318',
 'http://127.0.0.2:4318','http://example.com:4318',
 'http://127.0.0.1:4317','http://localhost:4317','http://127.0.0.1:04317',
 'http://127.0.0.1','http://127.0.0.1:80',
 'http://127.0.0.1:4318/path','http://127.0.0.1:4318?mode=test','http://127.0.0.1:4318#fragment',
 'http://user:placeholder@127.0.0.1:4318',
])test(`reject unsupported or unsafe browser target ${String(input)}`,()=>{
 assert.throws(()=>browserTarget(input));
});
