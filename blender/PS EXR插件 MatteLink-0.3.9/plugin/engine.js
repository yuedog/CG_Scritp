var MatteEngine = (() => {
  var __defProp = Object.defineProperty;
  var __getOwnPropNames = Object.getOwnPropertyNames;
  var __defNormalProp = (obj, key, value) => key in obj ? __defProp(obj, key, { enumerable: true, configurable: true, writable: true, value }) : obj[key] = value;
  var __commonJS = (cb, mod) => function __require() {
    try {
      return mod || (0, cb[__getOwnPropNames(cb)[0]])((mod = { exports: {} }).exports, mod), mod.exports;
    } catch (e) {
      throw mod = 0, e;
    }
  };
  var __publicField = (obj, key, value) => __defNormalProp(obj, typeof key !== "symbol" ? key + "" : key, value);

  // outputs/MatteLink-0.3.9/src/utf8.js
  var require_utf8 = __commonJS({
    "outputs/MatteLink-0.3.9/src/utf8.js"() {
      "use strict";
      if (typeof globalThis.TextDecoder === "undefined") globalThis.TextDecoder = class {
        decode(input = new Uint8Array()) {
          const a = input instanceof ArrayBuffer ? new Uint8Array(input) : new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
          let out = "";
          for (let i = 0; i < a.length; ) {
            const b = a[i];
            let cp = b, n = 1;
            if (b >= 194 && b <= 223) {
              cp = b & 31;
              n = 2;
            } else if (b >= 224 && b <= 239) {
              cp = b & 15;
              n = 3;
            } else if (b >= 240 && b <= 244) {
              cp = b & 7;
              n = 4;
            } else if (b >= 128) {
              out += "\uFFFD";
              i++;
              continue;
            }
            let ok = i + n <= a.length;
            for (let j = 1; j < n && ok; j++) {
              if ((a[i + j] & 192) !== 128) ok = false;
              else cp = cp << 6 | a[i + j] & 63;
            }
            if (!ok || n === 2 && cp < 128 || n === 3 && cp < 2048 || n === 4 && cp < 65536 || cp > 1114111 || cp >= 55296 && cp <= 57343) {
              out += "\uFFFD";
              i++;
            } else {
              out += String.fromCodePoint(cp);
              i += n;
            }
          }
          return out;
        }
      };
      if (typeof globalThis.TextEncoder === "undefined") globalThis.TextEncoder = class {
        encode(s = "") {
          const out = [];
          for (const c of String(s)) {
            let n = c.codePointAt(0);
            if (n >= 55296 && n <= 57343) n = 65533;
            if (n < 128) out.push(n);
            else if (n < 2048) out.push(192 | n >> 6, 128 | n & 63);
            else if (n < 65536) out.push(224 | n >> 12, 128 | n >> 6 & 63, 128 | n & 63);
            else out.push(240 | n >> 18, 128 | n >> 12 & 63, 128 | n >> 6 & 63, 128 | n & 63);
          }
          return new Uint8Array(out);
        }
      };
    }
  });

  // work/native-build/node_modules/.pnpm/fflate@0.8.3/node_modules/fflate/lib/browser.cjs
  var require_browser = __commonJS({
    "work/native-build/node_modules/.pnpm/fflate@0.8.3/node_modules/fflate/lib/browser.cjs"(exports) {
      "use strict";
      exports.deflate = deflate;
      exports.deflateSync = deflateSync;
      exports.inflate = inflate;
      exports.inflateSync = inflateSync;
      exports.gzip = gzip;
      exports.compress = gzip;
      exports.gzipSync = gzipSync;
      exports.compressSync = gzipSync;
      exports.gunzip = gunzip;
      exports.gunzipSync = gunzipSync;
      exports.zlib = zlib;
      exports.zlibSync = zlibSync;
      exports.unzlib = unzlib;
      exports.unzlibSync = unzlibSync;
      exports.gzip = gzip;
      exports.compress = gzip;
      exports.decompress = decompress;
      exports.decompressSync = decompressSync;
      exports.strToU8 = strToU8;
      exports.strFromU8 = strFromU8;
      exports.zip = zip;
      exports.zipSync = zipSync;
      exports.unzip = unzip;
      exports.unzipSync = unzipSync;
      var ch2 = {};
      var node_worker_1 = {};
      node_worker_1["default"] = (function(c, id, msg, transfer, cb) {
        var w = new Worker(ch2[id] || (ch2[id] = URL.createObjectURL(new Blob([
          c + ';addEventListener("error",function(e){e=e.error;postMessage({$e$:[e.message,e.code,e.stack]})})'
        ], { type: "text/javascript" }))));
        w.onmessage = function(e) {
          var d = e.data, ed = d.$e$;
          if (ed) {
            var err2 = new Error(ed[0]);
            err2["code"] = ed[1];
            err2.stack = ed[2];
            cb(err2, null);
          } else
            cb(null, d);
        };
        w.postMessage(msg, transfer);
        return w;
      });
      var u8 = Uint8Array;
      var u16 = Uint16Array;
      var i32 = Int32Array;
      var fleb = new u8([
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        1,
        1,
        1,
        1,
        2,
        2,
        2,
        2,
        3,
        3,
        3,
        3,
        4,
        4,
        4,
        4,
        5,
        5,
        5,
        5,
        0,
        /* unused */
        0,
        0,
        /* impossible */
        0
      ]);
      var fdeb = new u8([
        0,
        0,
        0,
        0,
        1,
        1,
        2,
        2,
        3,
        3,
        4,
        4,
        5,
        5,
        6,
        6,
        7,
        7,
        8,
        8,
        9,
        9,
        10,
        10,
        11,
        11,
        12,
        12,
        13,
        13,
        /* unused */
        0,
        0
      ]);
      var clim = new u8([16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]);
      var freb = function(eb, start) {
        var b = new u16(31);
        for (var i2 = 0; i2 < 31; ++i2) {
          b[i2] = start += 1 << eb[i2 - 1];
        }
        var r = new i32(b[30]);
        for (var i2 = 1; i2 < 30; ++i2) {
          for (var j = b[i2]; j < b[i2 + 1]; ++j) {
            r[j] = j - b[i2] << 5 | i2;
          }
        }
        return { b, r };
      };
      var _a = freb(fleb, 2);
      var fl = _a.b;
      var revfl = _a.r;
      fl[28] = 258, revfl[258] = 28;
      var _b = freb(fdeb, 0);
      var fd = _b.b;
      var revfd = _b.r;
      var rev = new u16(32768);
      for (i = 0; i < 32768; ++i) {
        x = (i & 43690) >> 1 | (i & 21845) << 1;
        x = (x & 52428) >> 2 | (x & 13107) << 2;
        x = (x & 61680) >> 4 | (x & 3855) << 4;
        rev[i] = ((x & 65280) >> 8 | (x & 255) << 8) >> 1;
      }
      var x;
      var i;
      var hMap = (function(cd, mb, r) {
        var s = cd.length;
        var i2 = 0;
        var l = new u16(mb);
        for (; i2 < s; ++i2) {
          if (cd[i2])
            ++l[cd[i2] - 1];
        }
        var le = new u16(mb);
        for (i2 = 1; i2 < mb; ++i2) {
          le[i2] = le[i2 - 1] + l[i2 - 1] << 1;
        }
        var co;
        if (r) {
          co = new u16(1 << mb);
          var rvb = 15 - mb;
          for (i2 = 0; i2 < s; ++i2) {
            if (cd[i2]) {
              var sv = i2 << 4 | cd[i2];
              var r_1 = mb - cd[i2];
              var v = le[cd[i2] - 1]++ << r_1;
              for (var m = v | (1 << r_1) - 1; v <= m; ++v) {
                co[rev[v] >> rvb] = sv;
              }
            }
          }
        } else {
          co = new u16(s);
          for (i2 = 0; i2 < s; ++i2) {
            if (cd[i2]) {
              co[i2] = rev[le[cd[i2] - 1]++] >> 15 - cd[i2];
            }
          }
        }
        return co;
      });
      var flt = new u8(288);
      for (i = 0; i < 144; ++i)
        flt[i] = 8;
      var i;
      for (i = 144; i < 256; ++i)
        flt[i] = 9;
      var i;
      for (i = 256; i < 280; ++i)
        flt[i] = 7;
      var i;
      for (i = 280; i < 288; ++i)
        flt[i] = 8;
      var i;
      var fdt = new u8(32);
      for (i = 0; i < 32; ++i)
        fdt[i] = 5;
      var i;
      var flm = /* @__PURE__ */ hMap(flt, 9, 0);
      var flrm = /* @__PURE__ */ hMap(flt, 9, 1);
      var fdm = /* @__PURE__ */ hMap(fdt, 5, 0);
      var fdrm = /* @__PURE__ */ hMap(fdt, 5, 1);
      var max = function(a) {
        var m = a[0];
        for (var i2 = 1; i2 < a.length; ++i2) {
          if (a[i2] > m)
            m = a[i2];
        }
        return m;
      };
      var bits = function(d, p, m) {
        var o = p / 8 | 0;
        return (d[o] | d[o + 1] << 8) >> (p & 7) & m;
      };
      var bits16 = function(d, p) {
        var o = p / 8 | 0;
        return (d[o] | d[o + 1] << 8 | d[o + 2] << 16) >> (p & 7);
      };
      var shft = function(p) {
        return (p + 7) / 8 | 0;
      };
      var slc = function(v, s, e) {
        if (s == null || s < 0)
          s = 0;
        if (e == null || e > v.length)
          e = v.length;
        return new u8(v.subarray(s, e));
      };
      exports.FlateErrorCode = {
        UnexpectedEOF: 0,
        InvalidBlockType: 1,
        InvalidLengthLiteral: 2,
        InvalidDistance: 3,
        StreamFinished: 4,
        NoStreamHandler: 5,
        InvalidHeader: 6,
        NoCallback: 7,
        InvalidUTF8: 8,
        ExtraFieldTooLong: 9,
        InvalidDate: 10,
        FilenameTooLong: 11,
        StreamFinishing: 12,
        InvalidZipData: 13,
        UnknownCompressionMethod: 14
      };
      var ec = [
        "unexpected EOF",
        "invalid block type",
        "invalid length/literal",
        "invalid distance",
        "stream finished",
        "no stream handler",
        ,
        // determined by compression function
        "no callback",
        "invalid UTF-8 data",
        "extra field too long",
        "date not in range 1980-2099",
        "filename too long",
        "stream finishing",
        "invalid zip data"
        // determined by unknown compression method
      ];
      var err = function(ind, msg, nt) {
        var e = new Error(msg || ec[ind]);
        e.code = ind;
        if (Error.captureStackTrace)
          Error.captureStackTrace(e, err);
        if (!nt)
          throw e;
        return e;
      };
      var inflt = function(dat, st, buf, dict) {
        var sl = dat.length, dl = dict ? dict.length : 0;
        if (!sl || st.f && !st.l)
          return buf || new u8(0);
        var noBuf = !buf;
        var resize = noBuf || st.i != 2;
        var noSt = st.i;
        if (noBuf)
          buf = new u8(sl * 3);
        var cbuf = function(l2) {
          var bl = buf.length;
          if (l2 > bl) {
            var nbuf = new u8(Math.max(bl * 2, l2));
            nbuf.set(buf);
            buf = nbuf;
          }
        };
        var final = st.f || 0, pos = st.p || 0, bt = st.b || 0, lm = st.l, dm = st.d, lbt = st.m, dbt = st.n;
        var tbts = sl * 8;
        do {
          if (!lm) {
            final = bits(dat, pos, 1);
            var type = bits(dat, pos + 1, 3);
            pos += 3;
            if (!type) {
              var s = shft(pos) + 4, l = dat[s - 4] | dat[s - 3] << 8, t = s + l;
              if (t > sl) {
                if (noSt)
                  err(0);
                break;
              }
              if (resize)
                cbuf(bt + l);
              buf.set(dat.subarray(s, t), bt);
              st.b = bt += l, st.p = pos = t * 8, st.f = final;
              continue;
            } else if (type == 1)
              lm = flrm, dm = fdrm, lbt = 9, dbt = 5;
            else if (type == 2) {
              var hLit = bits(dat, pos, 31) + 257, hcLen = bits(dat, pos + 10, 15) + 4;
              var tl = hLit + bits(dat, pos + 5, 31) + 1;
              pos += 14;
              var ldt = new u8(tl);
              var clt = new u8(19);
              for (var i2 = 0; i2 < hcLen; ++i2) {
                clt[clim[i2]] = bits(dat, pos + i2 * 3, 7);
              }
              pos += hcLen * 3;
              var clb = max(clt), clbmsk = (1 << clb) - 1;
              var clm = hMap(clt, clb, 1);
              for (var i2 = 0; i2 < tl; ) {
                var r = clm[bits(dat, pos, clbmsk)];
                pos += r & 15;
                var s = r >> 4;
                if (s < 16) {
                  ldt[i2++] = s;
                } else {
                  var c = 0, n = 0;
                  if (s == 16)
                    n = 3 + bits(dat, pos, 3), pos += 2, c = ldt[i2 - 1];
                  else if (s == 17)
                    n = 3 + bits(dat, pos, 7), pos += 3;
                  else if (s == 18)
                    n = 11 + bits(dat, pos, 127), pos += 7;
                  while (n--)
                    ldt[i2++] = c;
                }
              }
              var lt = ldt.subarray(0, hLit), dt = ldt.subarray(hLit);
              lbt = max(lt);
              dbt = max(dt);
              lm = hMap(lt, lbt, 1);
              dm = hMap(dt, dbt, 1);
            } else
              err(1);
            if (pos > tbts) {
              if (noSt)
                err(0);
              break;
            }
          }
          if (resize)
            cbuf(bt + 131072);
          var lms = (1 << lbt) - 1, dms = (1 << dbt) - 1;
          var lpos = pos;
          for (; ; lpos = pos) {
            var c = lm[bits16(dat, pos) & lms], sym = c >> 4;
            pos += c & 15;
            if (pos > tbts) {
              if (noSt)
                err(0);
              break;
            }
            if (!c)
              err(2);
            if (sym < 256)
              buf[bt++] = sym;
            else if (sym == 256) {
              lpos = pos, lm = null;
              break;
            } else {
              var add = sym - 254;
              if (sym > 264) {
                var i2 = sym - 257, b = fleb[i2];
                add = bits(dat, pos, (1 << b) - 1) + fl[i2];
                pos += b;
              }
              var d = dm[bits16(dat, pos) & dms], dsym = d >> 4;
              if (!d)
                err(3);
              pos += d & 15;
              var dt = fd[dsym];
              if (dsym > 3) {
                var b = fdeb[dsym];
                dt += bits16(dat, pos) & (1 << b) - 1, pos += b;
              }
              if (pos > tbts) {
                if (noSt)
                  err(0);
                break;
              }
              if (resize)
                cbuf(bt + 131072);
              var end = bt + add;
              if (bt < dt) {
                var shift = dl - dt, dend = Math.min(dt, end);
                if (shift + bt < 0)
                  err(3);
                for (; bt < dend; ++bt)
                  buf[bt] = dict[shift + bt];
              }
              for (; bt < end; ++bt)
                buf[bt] = buf[bt - dt];
            }
          }
          st.l = lm, st.p = lpos, st.b = bt, st.f = final;
          if (lm)
            final = 1, st.m = lbt, st.d = dm, st.n = dbt;
        } while (!final);
        return bt != buf.length && noBuf ? slc(buf, 0, bt) : buf.subarray(0, bt);
      };
      var wbits = function(d, p, v) {
        v <<= p & 7;
        var o = p / 8 | 0;
        d[o] |= v;
        d[o + 1] |= v >> 8;
      };
      var wbits16 = function(d, p, v) {
        v <<= p & 7;
        var o = p / 8 | 0;
        d[o] |= v;
        d[o + 1] |= v >> 8;
        d[o + 2] |= v >> 16;
      };
      var hTree = function(d, mb) {
        var t = [];
        for (var i2 = 0; i2 < d.length; ++i2) {
          if (d[i2])
            t.push({ s: i2, f: d[i2] });
        }
        var s = t.length;
        var t2 = t.slice();
        if (!s)
          return { t: et, l: 0 };
        if (s == 1) {
          var v = new u8(t[0].s + 1);
          v[t[0].s] = 1;
          return { t: v, l: 1 };
        }
        t.sort(function(a, b) {
          return a.f - b.f;
        });
        t.push({ s: -1, f: 25001 });
        var l = t[0], r = t[1], i0 = 0, i1 = 1, i22 = 2;
        t[0] = { s: -1, f: l.f + r.f, l, r };
        while (i1 != s - 1) {
          l = t[t[i0].f < t[i22].f ? i0++ : i22++];
          r = t[i0 != i1 && t[i0].f < t[i22].f ? i0++ : i22++];
          t[i1++] = { s: -1, f: l.f + r.f, l, r };
        }
        var maxSym = t2[0].s;
        for (var i2 = 1; i2 < s; ++i2) {
          if (t2[i2].s > maxSym)
            maxSym = t2[i2].s;
        }
        var tr = new u16(maxSym + 1);
        var mbt = ln(t[i1 - 1], tr, 0);
        if (mbt > mb) {
          var i2 = 0, dt = 0;
          var lft = mbt - mb, cst = 1 << lft;
          t2.sort(function(a, b) {
            return tr[b.s] - tr[a.s] || a.f - b.f;
          });
          for (; i2 < s; ++i2) {
            var i2_1 = t2[i2].s;
            if (tr[i2_1] > mb) {
              dt += cst - (1 << mbt - tr[i2_1]);
              tr[i2_1] = mb;
            } else
              break;
          }
          dt >>= lft;
          while (dt > 0) {
            var i2_2 = t2[i2].s;
            if (tr[i2_2] < mb)
              dt -= 1 << mb - tr[i2_2]++ - 1;
            else
              ++i2;
          }
          for (; i2 >= 0 && dt; --i2) {
            var i2_3 = t2[i2].s;
            if (tr[i2_3] == mb) {
              --tr[i2_3];
              ++dt;
            }
          }
          mbt = mb;
        }
        return { t: new u8(tr), l: mbt };
      };
      var ln = function(n, l, d) {
        return n.s == -1 ? Math.max(ln(n.l, l, d + 1), ln(n.r, l, d + 1)) : l[n.s] = d;
      };
      var lc = function(c) {
        var s = c.length;
        while (s && !c[--s])
          ;
        var cl = new u16(++s);
        var cli = 0, cln = c[0], cls = 1;
        var w = function(v) {
          cl[cli++] = v;
        };
        for (var i2 = 1; i2 <= s; ++i2) {
          if (c[i2] == cln && i2 != s)
            ++cls;
          else {
            if (!cln && cls > 2) {
              for (; cls > 138; cls -= 138)
                w(32754);
              if (cls > 2) {
                w(cls > 10 ? cls - 11 << 5 | 28690 : cls - 3 << 5 | 12305);
                cls = 0;
              }
            } else if (cls > 3) {
              w(cln), --cls;
              for (; cls > 6; cls -= 6)
                w(8304);
              if (cls > 2)
                w(cls - 3 << 5 | 8208), cls = 0;
            }
            while (cls--)
              w(cln);
            cls = 1;
            cln = c[i2];
          }
        }
        return { c: cl.subarray(0, cli), n: s };
      };
      var clen = function(cf, cl) {
        var l = 0;
        for (var i2 = 0; i2 < cl.length; ++i2)
          l += cf[i2] * cl[i2];
        return l;
      };
      var wfblk = function(out, pos, dat) {
        var s = dat.length;
        var o = shft(pos + 2);
        out[o] = s & 255;
        out[o + 1] = s >> 8;
        out[o + 2] = out[o] ^ 255;
        out[o + 3] = out[o + 1] ^ 255;
        for (var i2 = 0; i2 < s; ++i2)
          out[o + i2 + 4] = dat[i2];
        return (o + 4 + s) * 8;
      };
      var wblk = function(dat, out, final, syms, lf, df, eb, li, bs, bl, p) {
        wbits(out, p++, final);
        ++lf[256];
        var _a2 = hTree(lf, 15), dlt = _a2.t, mlb = _a2.l;
        var _b2 = hTree(df, 15), ddt = _b2.t, mdb = _b2.l;
        var _c = lc(dlt), lclt = _c.c, nlc = _c.n;
        var _d = lc(ddt), lcdt = _d.c, ndc = _d.n;
        var lcfreq = new u16(19);
        for (var i2 = 0; i2 < lclt.length; ++i2)
          ++lcfreq[lclt[i2] & 31];
        for (var i2 = 0; i2 < lcdt.length; ++i2)
          ++lcfreq[lcdt[i2] & 31];
        var _e = hTree(lcfreq, 7), lct = _e.t, mlcb = _e.l;
        var nlcc = 19;
        for (; nlcc > 4 && !lct[clim[nlcc - 1]]; --nlcc)
          ;
        var flen = bl + 5 << 3;
        var ftlen = clen(lf, flt) + clen(df, fdt) + eb;
        var dtlen = clen(lf, dlt) + clen(df, ddt) + eb + 14 + 3 * nlcc + clen(lcfreq, lct) + 2 * lcfreq[16] + 3 * lcfreq[17] + 7 * lcfreq[18];
        if (bs >= 0 && flen <= ftlen && flen <= dtlen)
          return wfblk(out, p, dat.subarray(bs, bs + bl));
        var lm, ll, dm, dl;
        wbits(out, p, 1 + (dtlen < ftlen)), p += 2;
        if (dtlen < ftlen) {
          lm = hMap(dlt, mlb, 0), ll = dlt, dm = hMap(ddt, mdb, 0), dl = ddt;
          var llm = hMap(lct, mlcb, 0);
          wbits(out, p, nlc - 257);
          wbits(out, p + 5, ndc - 1);
          wbits(out, p + 10, nlcc - 4);
          p += 14;
          for (var i2 = 0; i2 < nlcc; ++i2)
            wbits(out, p + 3 * i2, lct[clim[i2]]);
          p += 3 * nlcc;
          var lcts = [lclt, lcdt];
          for (var it = 0; it < 2; ++it) {
            var clct = lcts[it];
            for (var i2 = 0; i2 < clct.length; ++i2) {
              var len = clct[i2] & 31;
              wbits(out, p, llm[len]), p += lct[len];
              if (len > 15)
                wbits(out, p, clct[i2] >> 5 & 127), p += clct[i2] >> 12;
            }
          }
        } else {
          lm = flm, ll = flt, dm = fdm, dl = fdt;
        }
        for (var i2 = 0; i2 < li; ++i2) {
          var sym = syms[i2];
          if (sym > 255) {
            var len = sym >> 18 & 31;
            wbits16(out, p, lm[len + 257]), p += ll[len + 257];
            if (len > 7)
              wbits(out, p, sym >> 23 & 31), p += fleb[len];
            var dst = sym & 31;
            wbits16(out, p, dm[dst]), p += dl[dst];
            if (dst > 3)
              wbits16(out, p, sym >> 5 & 8191), p += fdeb[dst];
          } else {
            wbits16(out, p, lm[sym]), p += ll[sym];
          }
        }
        wbits16(out, p, lm[256]);
        return p + ll[256];
      };
      var deo = /* @__PURE__ */ new i32([65540, 131080, 131088, 131104, 262176, 1048704, 1048832, 2114560, 2117632]);
      var et = /* @__PURE__ */ new u8(0);
      var dflt = function(dat, lvl, plvl, pre, post, st) {
        var s = st.z || dat.length;
        var o = new u8(pre + s + 5 * (1 + Math.ceil(s / 7e3)) + post);
        var w = o.subarray(pre, o.length - post);
        var lst = st.l;
        var pos = (st.r || 0) & 7;
        if (lvl) {
          if (pos)
            w[0] = st.r >> 3;
          var opt = deo[lvl - 1];
          var n = opt >> 13, c = opt & 8191;
          var msk_1 = (1 << plvl) - 1;
          var prev = st.p || new u16(32768), head = st.h || new u16(msk_1 + 1);
          var bs1_1 = Math.ceil(plvl / 3), bs2_1 = 2 * bs1_1;
          var hsh = function(i3) {
            return (dat[i3] ^ dat[i3 + 1] << bs1_1 ^ dat[i3 + 2] << bs2_1) & msk_1;
          };
          var syms = new i32(25e3);
          var lf = new u16(288), df = new u16(32);
          var lc_1 = 0, eb = 0, i2 = st.i || 0, li = 0, wi = st.w || 0, bs = 0;
          for (; i2 + 2 < s; ++i2) {
            var hv = hsh(i2);
            var imod = i2 & 32767, pimod = head[hv];
            prev[imod] = pimod;
            head[hv] = imod;
            if (wi <= i2) {
              var rem = s - i2;
              if ((lc_1 > 7e3 || li > 24576) && (rem > 423 || !lst)) {
                pos = wblk(dat, w, 0, syms, lf, df, eb, li, bs, i2 - bs, pos);
                li = lc_1 = eb = 0, bs = i2;
                for (var j = 0; j < 286; ++j)
                  lf[j] = 0;
                for (var j = 0; j < 30; ++j)
                  df[j] = 0;
              }
              var l = 2, d = 0, ch_1 = c, dif = imod - pimod & 32767;
              if (rem > 2 && hv == hsh(i2 - dif)) {
                var maxn = Math.min(n, rem) - 1;
                var maxd = Math.min(32767, i2);
                var ml = Math.min(258, rem);
                while (dif <= maxd && --ch_1 && imod != pimod) {
                  if (dat[i2 + l] == dat[i2 + l - dif]) {
                    var nl = 0;
                    for (; nl < ml && dat[i2 + nl] == dat[i2 + nl - dif]; ++nl)
                      ;
                    if (nl > l) {
                      l = nl, d = dif;
                      if (nl > maxn)
                        break;
                      var mmd = Math.min(dif, nl - 2);
                      var md = 0;
                      for (var j = 0; j < mmd; ++j) {
                        var ti = i2 - dif + j & 32767;
                        var pti = prev[ti];
                        var cd = ti - pti & 32767;
                        if (cd > md)
                          md = cd, pimod = ti;
                      }
                    }
                  }
                  imod = pimod, pimod = prev[imod];
                  dif += imod - pimod & 32767;
                }
              }
              if (d) {
                syms[li++] = 268435456 | revfl[l] << 18 | revfd[d];
                var lin = revfl[l] & 31, din = revfd[d] & 31;
                eb += fleb[lin] + fdeb[din];
                ++lf[257 + lin];
                ++df[din];
                wi = i2 + l;
                ++lc_1;
              } else {
                syms[li++] = dat[i2];
                ++lf[dat[i2]];
              }
            }
          }
          for (i2 = Math.max(i2, wi); i2 < s; ++i2) {
            syms[li++] = dat[i2];
            ++lf[dat[i2]];
          }
          pos = wblk(dat, w, lst, syms, lf, df, eb, li, bs, i2 - bs, pos);
          if (!lst) {
            st.r = pos & 7 | w[pos / 8 | 0] << 3;
            pos -= 7;
            st.h = head, st.p = prev, st.i = i2, st.w = wi;
          }
        } else {
          for (var i2 = st.w || 0; i2 < s + lst; i2 += 65535) {
            var e = i2 + 65535;
            if (e >= s) {
              w[pos / 8 | 0] = lst;
              e = s;
            }
            pos = wfblk(w, pos + 1, dat.subarray(i2, e));
          }
          st.i = s;
        }
        return slc(o, 0, pre + shft(pos) + post);
      };
      var crct = /* @__PURE__ */ (function() {
        var t = new Int32Array(256);
        for (var i2 = 0; i2 < 256; ++i2) {
          var c = i2, k = 9;
          while (--k)
            c = (c & 1 && -306674912) ^ c >>> 1;
          t[i2] = c;
        }
        return t;
      })();
      var crc = function() {
        var c = -1;
        return {
          p: function(d) {
            var cr = c;
            for (var i2 = 0; i2 < d.length; ++i2)
              cr = crct[cr & 255 ^ d[i2]] ^ cr >>> 8;
            c = cr;
          },
          d: function() {
            return ~c;
          }
        };
      };
      var adler = function() {
        var a = 1, b = 0;
        return {
          p: function(d) {
            var n = a, m = b;
            var l = d.length | 0;
            for (var i2 = 0; i2 != l; ) {
              var e = Math.min(i2 + 2655, l);
              for (; i2 < e; ++i2)
                m += n += d[i2];
              n = (n & 65535) + 15 * (n >> 16), m = (m & 65535) + 15 * (m >> 16);
            }
            a = n, b = m;
          },
          d: function() {
            a %= 65521, b %= 65521;
            return (a & 255) << 24 | (a & 65280) << 8 | (b & 255) << 8 | b >> 8;
          }
        };
      };
      var dopt = function(dat, opt, pre, post, st) {
        if (!st) {
          st = { l: 1 };
          if (opt.dictionary) {
            var dict = opt.dictionary.subarray(-32768);
            var newDat = new u8(dict.length + dat.length);
            newDat.set(dict);
            newDat.set(dat, dict.length);
            dat = newDat;
            st.w = dict.length;
          }
        }
        return dflt(dat, opt.level == null ? 6 : opt.level, opt.mem == null ? st.l ? Math.ceil(Math.max(8, Math.min(13, Math.log(dat.length))) * 1.5) : 20 : 12 + opt.mem, pre, post, st);
      };
      var mrg = function(a, b) {
        var o = {};
        for (var k in a)
          o[k] = a[k];
        for (var k in b)
          o[k] = b[k];
        return o;
      };
      var wcln = function(fn, fnStr, td2) {
        var dt = fn();
        var st = fn.toString();
        var ks = st.slice(st.indexOf("[") + 1, st.lastIndexOf("]")).replace(/\s+/g, "").split(",");
        for (var i2 = 0; i2 < dt.length; ++i2) {
          var v = dt[i2], k = ks[i2];
          if (typeof v == "function") {
            fnStr += ";" + k + "=";
            var st_1 = v.toString();
            if (v.prototype) {
              if (st_1.indexOf("[native code]") != -1) {
                var spInd = st_1.indexOf(" ", 8) + 1;
                fnStr += st_1.slice(spInd, st_1.indexOf("(", spInd));
              } else {
                fnStr += st_1;
                for (var t in v.prototype)
                  fnStr += ";" + k + ".prototype." + t + "=" + v.prototype[t].toString();
              }
            } else
              fnStr += st_1;
          } else
            td2[k] = v;
        }
        return fnStr;
      };
      var ch = [];
      var cbfs = function(v) {
        var tl = [];
        for (var k in v) {
          if (v[k].buffer) {
            tl.push((v[k] = new v[k].constructor(v[k])).buffer);
          }
        }
        return tl;
      };
      var wrkr = function(fns, init, id, cb) {
        if (!ch[id]) {
          var fnStr = "", td_1 = {}, m = fns.length - 1;
          for (var i2 = 0; i2 < m; ++i2)
            fnStr = wcln(fns[i2], fnStr, td_1);
          ch[id] = { c: wcln(fns[m], fnStr, td_1), e: td_1 };
        }
        var td2 = mrg({}, ch[id].e);
        return (0, node_worker_1.default)(ch[id].c + ";onmessage=function(e){for(var k in e.data)self[k]=e.data[k];onmessage=" + init.toString() + "}", id, td2, cbfs(td2), cb);
      };
      var bInflt = function() {
        return [u8, u16, i32, fleb, fdeb, clim, fl, fd, flrm, fdrm, rev, ec, hMap, max, bits, bits16, shft, slc, err, inflt, inflateSync, pbf, gopt];
      };
      var bDflt = function() {
        return [u8, u16, i32, fleb, fdeb, clim, revfl, revfd, flm, flt, fdm, fdt, rev, deo, et, hMap, wbits, wbits16, hTree, ln, lc, clen, wfblk, wblk, shft, slc, dflt, dopt, deflateSync, pbf];
      };
      var gze = function() {
        return [gzh, gzhl, wbytes, crc, crct];
      };
      var guze = function() {
        return [gzs, gzl];
      };
      var zle = function() {
        return [zlh, wbytes, adler];
      };
      var zule = function() {
        return [zls];
      };
      var pbf = function(msg) {
        return postMessage(msg, [msg.buffer]);
      };
      var gopt = function(o) {
        return o && {
          out: o.size && new u8(o.size),
          dictionary: o.dictionary
        };
      };
      var cbify = function(dat, opts, fns, init, id, cb) {
        var w = wrkr(fns, init, id, function(err2, dat2) {
          w.terminate();
          cb(err2, dat2);
        });
        w.postMessage([dat, opts], opts.consume ? [dat.buffer] : []);
        return function() {
          w.terminate();
        };
      };
      var astrm = function(strm) {
        strm.ondata = function(dat, final) {
          return postMessage([dat, final], [dat.buffer]);
        };
        return function(ev) {
          if (ev.data[0]) {
            strm.push(ev.data[0], ev.data[1]);
            postMessage([ev.data[0].length]);
          } else
            strm.flush(ev.data[1]);
        };
      };
      var astrmify = function(fns, strm, opts, init, id, flush, ext) {
        var t;
        var w = wrkr(fns, init, id, function(err2, dat) {
          if (err2)
            w.terminate(), strm.ondata.call(strm, err2);
          else if (!Array.isArray(dat))
            ext(dat);
          else if (dat.length == 1) {
            strm.queuedSize -= dat[0];
            if (strm.ondrain)
              strm.ondrain(dat[0]);
          } else {
            if (dat[1])
              w.terminate();
            strm.ondata.call(strm, err2, dat[0], dat[1]);
          }
        });
        w.postMessage(opts);
        strm.queuedSize = 0;
        strm.push = function(d, f) {
          if (!strm.ondata)
            err(5);
          if (t)
            strm.ondata(err(4, 0, 1), null, !!f);
          strm.queuedSize += d.length;
          w.postMessage([d, t = f], d.buffer instanceof ArrayBuffer ? [d.buffer] : []);
        };
        strm.terminate = function() {
          w.terminate();
        };
        if (flush) {
          strm.flush = function(sync) {
            w.postMessage([0, sync]);
          };
        }
      };
      var b2 = function(d, b) {
        return d[b] | d[b + 1] << 8;
      };
      var b4 = function(d, b) {
        return (d[b] | d[b + 1] << 8 | d[b + 2] << 16 | d[b + 3] << 24) >>> 0;
      };
      var b8 = function(d, b) {
        return b4(d, b) + b4(d, b + 4) * 4294967296;
      };
      var wbytes = function(d, b, v) {
        for (; v; ++b)
          d[b] = v, v >>>= 8;
      };
      var gzh = function(c, o) {
        var fn = o.filename;
        c[0] = 31, c[1] = 139, c[2] = 8, c[8] = o.level < 2 ? 4 : o.level == 9 ? 2 : 0, c[9] = 3;
        if (o.mtime != 0)
          wbytes(c, 4, Math.floor(new Date(o.mtime || Date.now()) / 1e3));
        if (fn) {
          c[3] = 8;
          for (var i2 = 0; i2 <= fn.length; ++i2)
            c[i2 + 10] = fn.charCodeAt(i2);
        }
      };
      var gzs = function(d) {
        if (d[0] != 31 || d[1] != 139 || d[2] != 8)
          err(6, "invalid gzip data");
        var flg = d[3];
        var st = 10;
        if (flg & 4)
          st += (d[10] | d[11] << 8) + 2;
        for (var zs = (flg >> 3 & 1) + (flg >> 4 & 1); zs > 0; zs -= !d[st++])
          ;
        return st + (flg & 2);
      };
      var gzl = function(d) {
        var l = d.length;
        return (d[l - 4] | d[l - 3] << 8 | d[l - 2] << 16 | d[l - 1] << 24) >>> 0;
      };
      var gzhl = function(o) {
        return 10 + (o.filename ? o.filename.length + 1 : 0);
      };
      var zlh = function(c, o) {
        var lv = o.level, fl2 = lv == 0 ? 0 : lv < 6 ? 1 : lv == 9 ? 3 : 2;
        c[0] = 120, c[1] = fl2 << 6 | (o.dictionary && 32);
        c[1] |= 31 - (c[0] << 8 | c[1]) % 31;
        if (o.dictionary) {
          var h = adler();
          h.p(o.dictionary);
          wbytes(c, 2, h.d());
        }
      };
      var zls = function(d, dict) {
        if ((d[0] & 15) != 8 || d[0] >> 4 > 7 || (d[0] << 8 | d[1]) % 31)
          err(6, "invalid zlib data");
        if ((d[1] >> 5 & 1) == +!dict)
          err(6, "invalid zlib data: " + (d[1] & 32 ? "need" : "unexpected") + " dictionary");
        return (d[1] >> 3 & 4) + 2;
      };
      function StrmOpt(opts, cb) {
        if (typeof opts == "function")
          cb = opts, opts = {};
        this.ondata = cb;
        return opts;
      }
      var Deflate = /* @__PURE__ */ (function() {
        function Deflate2(opts, cb) {
          if (typeof opts == "function")
            cb = opts, opts = {};
          this.ondata = cb;
          this.o = opts || {};
          this.s = { l: 0, i: 32768, w: 32768, z: 32768 };
          this.b = new u8(98304);
          if (this.o.dictionary) {
            var dict = this.o.dictionary.subarray(-32768);
            this.b.set(dict, 32768 - dict.length);
            this.s.i = 32768 - dict.length;
          }
        }
        Deflate2.prototype.p = function(c, f) {
          this.ondata(dopt(c, this.o, 0, 0, this.s), f);
        };
        Deflate2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (this.s.l)
            err(4);
          var endLen = chunk.length + this.s.z;
          if (endLen > this.b.length) {
            if (endLen > 2 * this.b.length - 32768) {
              var newBuf = new u8(endLen & -32768);
              newBuf.set(this.b.subarray(0, this.s.z));
              this.b = newBuf;
            }
            var split = this.b.length - this.s.z;
            this.b.set(chunk.subarray(0, split), this.s.z);
            this.s.z = this.b.length;
            this.p(this.b, false);
            this.b.set(this.b.subarray(-32768));
            this.b.set(chunk.subarray(split), 32768);
            this.s.z = chunk.length - split + 32768;
            this.s.i = 32766, this.s.w = 32768;
          } else {
            this.b.set(chunk, this.s.z);
            this.s.z += chunk.length;
          }
          this.s.l = final & 1;
          if (this.s.z > this.s.w + 8191 || final) {
            this.p(this.b, final || false);
            this.s.w = this.s.i, this.s.i -= 2;
          }
          if (final) {
            this.s = this.o = {};
            this.b = et;
          }
        };
        Deflate2.prototype.flush = function(sync) {
          if (!this.ondata)
            err(5);
          if (this.s.l)
            err(4);
          this.p(this.b, false);
          this.s.w = this.s.i, this.s.i -= 2;
          if (sync) {
            var c = new u8(6);
            c[0] = this.s.r >> 3;
            var ep = wfblk(c, this.s.r, et);
            this.s.r = 0;
            this.ondata(c.subarray(0, ep >> 3), false);
          }
        };
        return Deflate2;
      })();
      exports.Deflate = Deflate;
      var AsyncDeflate = /* @__PURE__ */ (function() {
        function AsyncDeflate2(opts, cb) {
          astrmify([
            bDflt,
            function() {
              return [astrm, Deflate];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Deflate(ev.data);
            onmessage = astrm(strm);
          }, 6, 1);
        }
        return AsyncDeflate2;
      })();
      exports.AsyncDeflate = AsyncDeflate;
      function deflate(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt
        ], function(ev) {
          return pbf(deflateSync(ev.data[0], ev.data[1]));
        }, 0, cb);
      }
      function deflateSync(data, opts) {
        return dopt(data, opts || {}, 0, 0);
      }
      var Inflate = /* @__PURE__ */ (function() {
        function Inflate2(opts, cb) {
          if (typeof opts == "function")
            cb = opts, opts = {};
          this.ondata = cb;
          var dict = opts && opts.dictionary && opts.dictionary.subarray(-32768);
          this.s = { i: 0, b: dict ? dict.length : 0 };
          this.o = new u8(32768);
          this.p = new u8(0);
          if (dict)
            this.o.set(dict);
        }
        Inflate2.prototype.e = function(c) {
          if (!this.ondata)
            err(5);
          if (this.d)
            err(4);
          if (!this.p.length)
            this.p = c;
          else if (c.length) {
            var n = new u8(this.p.length + c.length);
            n.set(this.p), n.set(c, this.p.length), this.p = n;
          }
        };
        Inflate2.prototype.c = function(final) {
          this.s.i = +(this.d = final || false);
          var bts = this.s.b;
          var dt = inflt(this.p, this.s, this.o);
          this.ondata(slc(dt, bts, this.s.b), this.d);
          this.o = slc(dt, this.s.b - 32768), this.s.b = this.o.length;
          this.p = slc(this.p, this.s.p / 8 | 0), this.s.p &= 7;
        };
        Inflate2.prototype.push = function(chunk, final) {
          this.e(chunk), this.c(final);
        };
        return Inflate2;
      })();
      exports.Inflate = Inflate;
      var AsyncInflate = /* @__PURE__ */ (function() {
        function AsyncInflate2(opts, cb) {
          astrmify([
            bInflt,
            function() {
              return [astrm, Inflate];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Inflate(ev.data);
            onmessage = astrm(strm);
          }, 7, 0);
        }
        return AsyncInflate2;
      })();
      exports.AsyncInflate = AsyncInflate;
      function inflate(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt
        ], function(ev) {
          return pbf(inflateSync(ev.data[0], gopt(ev.data[1])));
        }, 1, cb);
      }
      function inflateSync(data, opts) {
        return inflt(data, { i: 2 }, opts && opts.out, opts && opts.dictionary);
      }
      var Gzip = /* @__PURE__ */ (function() {
        function Gzip2(opts, cb) {
          this.c = crc();
          this.l = 0;
          this.v = 1;
          Deflate.call(this, opts, cb);
        }
        Gzip2.prototype.push = function(chunk, final) {
          this.c.p(chunk);
          this.l += chunk.length;
          Deflate.prototype.push.call(this, chunk, final);
        };
        Gzip2.prototype.p = function(c, f) {
          var raw = dopt(c, this.o, this.v && gzhl(this.o), f && 8, this.s);
          if (this.v)
            gzh(raw, this.o), this.v = 0;
          if (f)
            wbytes(raw, raw.length - 8, this.c.d()), wbytes(raw, raw.length - 4, this.l);
          this.ondata(raw, f);
        };
        Gzip2.prototype.flush = function(sync) {
          Deflate.prototype.flush.call(this, sync);
        };
        return Gzip2;
      })();
      exports.Gzip = Gzip;
      exports.Compress = Gzip;
      var AsyncGzip = /* @__PURE__ */ (function() {
        function AsyncGzip2(opts, cb) {
          astrmify([
            bDflt,
            gze,
            function() {
              return [astrm, Deflate, Gzip];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Gzip(ev.data);
            onmessage = astrm(strm);
          }, 8, 1);
        }
        return AsyncGzip2;
      })();
      exports.AsyncGzip = AsyncGzip;
      exports.AsyncCompress = AsyncGzip;
      function gzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt,
          gze,
          function() {
            return [gzipSync];
          }
        ], function(ev) {
          return pbf(gzipSync(ev.data[0], ev.data[1]));
        }, 2, cb);
      }
      function gzipSync(data, opts) {
        if (!opts)
          opts = {};
        var c = crc(), l = data.length;
        c.p(data);
        var d = dopt(data, opts, gzhl(opts), 8), s = d.length;
        return gzh(d, opts), wbytes(d, s - 8, c.d()), wbytes(d, s - 4, l), d;
      }
      var Gunzip = /* @__PURE__ */ (function() {
        function Gunzip2(opts, cb) {
          this.v = 1;
          this.r = 0;
          Inflate.call(this, opts, cb);
        }
        Gunzip2.prototype.push = function(chunk, final) {
          Inflate.prototype.e.call(this, chunk);
          this.r += chunk.length;
          if (this.v) {
            var p = this.p.subarray(this.v - 1);
            var s = p.length > 3 ? gzs(p) : 4;
            if (s > p.length) {
              if (!final)
                return;
            } else if (this.v > 1 && this.onmember) {
              this.onmember(this.r - p.length);
            }
            this.p = p.subarray(s), this.v = 0;
          }
          Inflate.prototype.c.call(this, 0);
          if (this.s.f && !this.s.l) {
            this.v = shft(this.s.p) + 9;
            this.s = { i: 0 };
            this.o = new u8(0);
            this.push(new u8(0), final);
          } else if (final) {
            Inflate.prototype.c.call(this, final);
          }
        };
        return Gunzip2;
      })();
      exports.Gunzip = Gunzip;
      var AsyncGunzip = /* @__PURE__ */ (function() {
        function AsyncGunzip2(opts, cb) {
          var _this = this;
          astrmify([
            bInflt,
            guze,
            function() {
              return [astrm, Inflate, Gunzip];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Gunzip(ev.data);
            strm.onmember = function(offset) {
              return postMessage(offset);
            };
            onmessage = astrm(strm);
          }, 9, 0, function(offset) {
            return _this.onmember && _this.onmember(offset);
          });
        }
        return AsyncGunzip2;
      })();
      exports.AsyncGunzip = AsyncGunzip;
      function gunzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt,
          guze,
          function() {
            return [gunzipSync];
          }
        ], function(ev) {
          return pbf(gunzipSync(ev.data[0], ev.data[1]));
        }, 3, cb);
      }
      function gunzipSync(data, opts) {
        var st = gzs(data);
        if (st + 8 > data.length)
          err(6, "invalid gzip data");
        return inflt(data.subarray(st, -8), { i: 2 }, opts && opts.out || new u8(gzl(data)), opts && opts.dictionary);
      }
      var Zlib = /* @__PURE__ */ (function() {
        function Zlib2(opts, cb) {
          this.c = adler();
          this.v = 1;
          Deflate.call(this, opts, cb);
        }
        Zlib2.prototype.push = function(chunk, final) {
          this.c.p(chunk);
          Deflate.prototype.push.call(this, chunk, final);
        };
        Zlib2.prototype.p = function(c, f) {
          var raw = dopt(c, this.o, this.v && (this.o.dictionary ? 6 : 2), f && 4, this.s);
          if (this.v)
            zlh(raw, this.o), this.v = 0;
          if (f)
            wbytes(raw, raw.length - 4, this.c.d());
          this.ondata(raw, f);
        };
        Zlib2.prototype.flush = function(sync) {
          Deflate.prototype.flush.call(this, sync);
        };
        return Zlib2;
      })();
      exports.Zlib = Zlib;
      var AsyncZlib = /* @__PURE__ */ (function() {
        function AsyncZlib2(opts, cb) {
          astrmify([
            bDflt,
            zle,
            function() {
              return [astrm, Deflate, Zlib];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Zlib(ev.data);
            onmessage = astrm(strm);
          }, 10, 1);
        }
        return AsyncZlib2;
      })();
      exports.AsyncZlib = AsyncZlib;
      function zlib(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt,
          zle,
          function() {
            return [zlibSync];
          }
        ], function(ev) {
          return pbf(zlibSync(ev.data[0], ev.data[1]));
        }, 4, cb);
      }
      function zlibSync(data, opts) {
        if (!opts)
          opts = {};
        var a = adler();
        a.p(data);
        var d = dopt(data, opts, opts.dictionary ? 6 : 2, 4);
        return zlh(d, opts), wbytes(d, d.length - 4, a.d()), d;
      }
      var Unzlib = /* @__PURE__ */ (function() {
        function Unzlib2(opts, cb) {
          Inflate.call(this, opts, cb);
          this.v = opts && opts.dictionary ? 2 : 1;
        }
        Unzlib2.prototype.push = function(chunk, final) {
          Inflate.prototype.e.call(this, chunk);
          if (this.v) {
            if (this.p.length < 6 && !final)
              return;
            this.p = this.p.subarray(zls(this.p, this.v - 1)), this.v = 0;
          }
          if (final) {
            if (this.p.length < 4)
              err(6, "invalid zlib data");
            this.p = this.p.subarray(0, -4);
          }
          Inflate.prototype.c.call(this, final);
        };
        return Unzlib2;
      })();
      exports.Unzlib = Unzlib;
      var AsyncUnzlib = /* @__PURE__ */ (function() {
        function AsyncUnzlib2(opts, cb) {
          astrmify([
            bInflt,
            zule,
            function() {
              return [astrm, Inflate, Unzlib];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Unzlib(ev.data);
            onmessage = astrm(strm);
          }, 11, 0);
        }
        return AsyncUnzlib2;
      })();
      exports.AsyncUnzlib = AsyncUnzlib;
      function unzlib(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt,
          zule,
          function() {
            return [unzlibSync];
          }
        ], function(ev) {
          return pbf(unzlibSync(ev.data[0], gopt(ev.data[1])));
        }, 5, cb);
      }
      function unzlibSync(data, opts) {
        return inflt(data.subarray(zls(data, opts && opts.dictionary), -4), { i: 2 }, opts && opts.out, opts && opts.dictionary);
      }
      var Decompress = /* @__PURE__ */ (function() {
        function Decompress2(opts, cb) {
          this.o = StrmOpt.call(this, opts, cb) || {};
          this.G = Gunzip;
          this.I = Inflate;
          this.Z = Unzlib;
        }
        Decompress2.prototype.i = function() {
          var _this = this;
          this.s.ondata = function(dat, final) {
            _this.ondata(dat, final);
          };
        };
        Decompress2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (!this.s) {
            if (this.p && this.p.length) {
              var n = new u8(this.p.length + chunk.length);
              n.set(this.p), n.set(chunk, this.p.length);
            } else
              this.p = chunk;
            if (this.p.length > 2) {
              this.s = this.p[0] == 31 && this.p[1] == 139 && this.p[2] == 8 ? new this.G(this.o) : (this.p[0] & 15) != 8 || this.p[0] >> 4 > 7 || (this.p[0] << 8 | this.p[1]) % 31 ? new this.I(this.o) : new this.Z(this.o);
              this.i();
              this.s.push(this.p, final);
              this.p = null;
            }
          } else
            this.s.push(chunk, final);
        };
        return Decompress2;
      })();
      exports.Decompress = Decompress;
      var AsyncDecompress = /* @__PURE__ */ (function() {
        function AsyncDecompress2(opts, cb) {
          Decompress.call(this, opts, cb);
          this.queuedSize = 0;
          this.G = AsyncGunzip;
          this.I = AsyncInflate;
          this.Z = AsyncUnzlib;
        }
        AsyncDecompress2.prototype.i = function() {
          var _this = this;
          this.s.ondata = function(err2, dat, final) {
            _this.ondata(err2, dat, final);
          };
          this.s.ondrain = function(size) {
            _this.queuedSize -= size;
            if (_this.ondrain)
              _this.ondrain(size);
          };
        };
        AsyncDecompress2.prototype.push = function(chunk, final) {
          this.queuedSize += chunk.length;
          Decompress.prototype.push.call(this, chunk, final);
        };
        return AsyncDecompress2;
      })();
      exports.AsyncDecompress = AsyncDecompress;
      function decompress(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return data[0] == 31 && data[1] == 139 && data[2] == 8 ? gunzip(data, opts, cb) : (data[0] & 15) != 8 || data[0] >> 4 > 7 || (data[0] << 8 | data[1]) % 31 ? inflate(data, opts, cb) : unzlib(data, opts, cb);
      }
      function decompressSync(data, opts) {
        return data[0] == 31 && data[1] == 139 && data[2] == 8 ? gunzipSync(data, opts) : (data[0] & 15) != 8 || data[0] >> 4 > 7 || (data[0] << 8 | data[1]) % 31 ? inflateSync(data, opts) : unzlibSync(data, opts);
      }
      var fltn = function(d, p, t, o) {
        for (var k in d) {
          var val = d[k], n = p + k, op = o;
          if (Array.isArray(val))
            op = mrg(o, val[1]), val = val[0];
          if (ArrayBuffer.isView(val))
            t[n] = [val, op];
          else {
            t[n += "/"] = [new u8(0), op];
            fltn(val, n, t, o);
          }
        }
      };
      var te = typeof TextEncoder != "undefined" && /* @__PURE__ */ new TextEncoder();
      var td = typeof TextDecoder != "undefined" && /* @__PURE__ */ new TextDecoder();
      var tds = 0;
      try {
        td.decode(et, { stream: true });
        tds = 1;
      } catch (e) {
      }
      var dutf8 = function(d) {
        for (var r = "", i2 = 0; ; ) {
          var c = d[i2++];
          var eb = (c > 127) + (c > 223) + (c > 239);
          if (i2 + eb > d.length)
            return { s: r, r: slc(d, i2 - 1) };
          if (!eb)
            r += String.fromCharCode(c);
          else if (eb == 3) {
            c = ((c & 15) << 18 | (d[i2++] & 63) << 12 | (d[i2++] & 63) << 6 | d[i2++] & 63) - 65536, r += String.fromCharCode(55296 | c >> 10, 56320 | c & 1023);
          } else if (eb & 1)
            r += String.fromCharCode((c & 31) << 6 | d[i2++] & 63);
          else
            r += String.fromCharCode((c & 15) << 12 | (d[i2++] & 63) << 6 | d[i2++] & 63);
        }
      };
      var DecodeUTF8 = /* @__PURE__ */ (function() {
        function DecodeUTF82(cb) {
          this.ondata = cb;
          if (tds)
            this.t = new TextDecoder();
          else
            this.p = et;
        }
        DecodeUTF82.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          final = !!final;
          if (this.t) {
            this.ondata(this.t.decode(chunk, { stream: true }), final);
            if (final) {
              if (this.t.decode().length)
                err(8);
              this.t = null;
            }
            return;
          }
          if (!this.p)
            err(4);
          var dat = new u8(this.p.length + chunk.length);
          dat.set(this.p);
          dat.set(chunk, this.p.length);
          var _a2 = dutf8(dat), s = _a2.s, r = _a2.r;
          if (final) {
            if (r.length)
              err(8);
            this.p = null;
          } else
            this.p = r;
          this.ondata(s, final);
        };
        return DecodeUTF82;
      })();
      exports.DecodeUTF8 = DecodeUTF8;
      var EncodeUTF8 = /* @__PURE__ */ (function() {
        function EncodeUTF82(cb) {
          this.ondata = cb;
        }
        EncodeUTF82.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (this.d)
            err(4);
          this.ondata(strToU8(chunk), this.d = final || false);
        };
        return EncodeUTF82;
      })();
      exports.EncodeUTF8 = EncodeUTF8;
      function strToU8(str, latin1) {
        if (latin1) {
          var ar_1 = new u8(str.length);
          for (var i2 = 0; i2 < str.length; ++i2)
            ar_1[i2] = str.charCodeAt(i2);
          return ar_1;
        }
        if (te)
          return te.encode(str);
        var l = str.length;
        var ar = new u8(str.length + (str.length >> 1));
        var ai = 0;
        var w = function(v) {
          ar[ai++] = v;
        };
        for (var i2 = 0; i2 < l; ++i2) {
          if (ai + 5 > ar.length) {
            var n = new u8(ai + 8 + (l - i2 << 1));
            n.set(ar);
            ar = n;
          }
          var c = str.charCodeAt(i2);
          if (c < 128 || latin1)
            w(c);
          else if (c < 2048)
            w(192 | c >> 6), w(128 | c & 63);
          else if (c > 55295 && c < 57344)
            c = 65536 + (c & 1023 << 10) | str.charCodeAt(++i2) & 1023, w(240 | c >> 18), w(128 | c >> 12 & 63), w(128 | c >> 6 & 63), w(128 | c & 63);
          else
            w(224 | c >> 12), w(128 | c >> 6 & 63), w(128 | c & 63);
        }
        return slc(ar, 0, ai);
      }
      function strFromU8(dat, latin1) {
        if (latin1) {
          var r = "";
          for (var i2 = 0; i2 < dat.length; i2 += 16384)
            r += String.fromCharCode.apply(null, dat.subarray(i2, i2 + 16384));
          return r;
        } else if (td) {
          return td.decode(dat);
        } else {
          var _a2 = dutf8(dat), s = _a2.s, r = _a2.r;
          if (r.length)
            err(8);
          return s;
        }
      }
      var dbf = function(l) {
        return l == 1 ? 3 : l < 6 ? 2 : l == 9 ? 1 : 0;
      };
      var slzh = function(d, b) {
        return b + 30 + b2(d, b + 26) + b2(d, b + 28);
      };
      var zh = function(d, b, z) {
        var fnl = b2(d, b + 28), efl = b2(d, b + 30), fn = strFromU8(d.subarray(b + 46, b + 46 + fnl), !(b2(d, b + 8) & 2048)), es = b + 46 + fnl;
        var _a2 = z64hs(d, es, efl, z, b4(d, b + 20), b4(d, b + 24), b4(d, b + 42)), sc = _a2[0], su = _a2[1], off = _a2[2];
        return [b2(d, b + 10), sc, su, fn, es + efl + b2(d, b + 32), off];
      };
      var z64hs = function(d, b, l, z, sc, su, off) {
        var nsc = sc == 4294967295, nsu = su == 4294967295, noff = off == 4294967295, e = b + l;
        var nf = nsc + nsu + noff;
        if (z && nf) {
          for (; b + 4 < e; b += 4 + b2(d, b + 2)) {
            if (b2(d, b) == 1) {
              return [
                nsc ? b8(d, b + 4 + 8 * nsu) : sc,
                nsu ? b8(d, b + 4) : su,
                noff ? b8(d, b + 4 + 8 * (nsu + nsc)) : off,
                1
              ];
            }
          }
          if (z < 2)
            err(13);
        }
        return [sc, su, off, 0];
      };
      var exfl = function(ex) {
        var le = 0;
        if (ex) {
          for (var k in ex) {
            var l = ex[k].length;
            if (l > 65535)
              err(9);
            le += l + 4;
          }
        }
        return le;
      };
      var wzh = function(d, b, f, fn, u, c, ce, co) {
        var fl2 = fn.length, ex = f.extra, col = co && co.length;
        var exl = exfl(ex);
        wbytes(d, b, ce != null ? 33639248 : 67324752), b += 4;
        if (ce != null)
          d[b++] = 20, d[b++] = f.os;
        d[b] = 20, b += 2;
        d[b++] = f.flag << 1 | (c < 0 && 8), d[b++] = u && 8;
        d[b++] = f.compression & 255, d[b++] = f.compression >> 8;
        var dt = new Date(f.mtime == null ? Date.now() : f.mtime), y = dt.getFullYear() - 1980;
        if (y < 0 || y > 119)
          err(10);
        wbytes(d, b, y << 25 | dt.getMonth() + 1 << 21 | dt.getDate() << 16 | dt.getHours() << 11 | dt.getMinutes() << 5 | dt.getSeconds() >> 1), b += 4;
        if (c != -1) {
          wbytes(d, b, f.crc);
          wbytes(d, b + 4, c < 0 ? -c - 2 : c);
          wbytes(d, b + 8, f.size);
        }
        wbytes(d, b + 12, fl2);
        wbytes(d, b + 14, exl), b += 16;
        if (ce != null) {
          wbytes(d, b, col);
          wbytes(d, b + 6, f.attrs);
          wbytes(d, b + 10, ce), b += 14;
        }
        d.set(fn, b);
        b += fl2;
        if (exl) {
          for (var k in ex) {
            var exf = ex[k], l = exf.length;
            wbytes(d, b, +k);
            wbytes(d, b + 2, l);
            d.set(exf, b + 4), b += 4 + l;
          }
        }
        if (col)
          d.set(co, b), b += col;
        return b;
      };
      var wzf = function(o, b, c, d, e) {
        wbytes(o, b, 101010256);
        wbytes(o, b + 8, c);
        wbytes(o, b + 10, c);
        wbytes(o, b + 12, d);
        wbytes(o, b + 16, e);
      };
      var ZipPassThrough = /* @__PURE__ */ (function() {
        function ZipPassThrough2(filename) {
          this.filename = filename;
          this.c = crc();
          this.size = 0;
          this.compression = 0;
        }
        ZipPassThrough2.prototype.process = function(chunk, final) {
          this.ondata(null, chunk, final);
        };
        ZipPassThrough2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          this.c.p(chunk);
          this.size += chunk.length;
          if (final)
            this.crc = this.c.d();
          this.process(chunk, final || false);
        };
        return ZipPassThrough2;
      })();
      exports.ZipPassThrough = ZipPassThrough;
      var ZipDeflate = /* @__PURE__ */ (function() {
        function ZipDeflate2(filename, opts) {
          var _this = this;
          if (!opts)
            opts = {};
          ZipPassThrough.call(this, filename);
          this.d = new Deflate(opts, function(dat, final) {
            _this.ondata(null, dat, final);
          });
          this.compression = 8;
          this.flag = dbf(opts.level);
        }
        ZipDeflate2.prototype.process = function(chunk, final) {
          try {
            this.d.push(chunk, final);
          } catch (e) {
            this.ondata(e, null, final);
          }
        };
        ZipDeflate2.prototype.push = function(chunk, final) {
          ZipPassThrough.prototype.push.call(this, chunk, final);
        };
        return ZipDeflate2;
      })();
      exports.ZipDeflate = ZipDeflate;
      var AsyncZipDeflate = /* @__PURE__ */ (function() {
        function AsyncZipDeflate2(filename, opts) {
          var _this = this;
          if (!opts)
            opts = {};
          ZipPassThrough.call(this, filename);
          this.d = new AsyncDeflate(opts, function(err2, dat, final) {
            _this.ondata(err2, dat, final);
          });
          this.compression = 8;
          this.flag = dbf(opts.level);
          this.terminate = this.d.terminate;
        }
        AsyncZipDeflate2.prototype.process = function(chunk, final) {
          this.d.push(chunk, final);
        };
        AsyncZipDeflate2.prototype.push = function(chunk, final) {
          ZipPassThrough.prototype.push.call(this, chunk, final);
        };
        return AsyncZipDeflate2;
      })();
      exports.AsyncZipDeflate = AsyncZipDeflate;
      var Zip = /* @__PURE__ */ (function() {
        function Zip2(cb) {
          this.ondata = cb;
          this.u = [];
          this.d = 1;
        }
        Zip2.prototype.add = function(file) {
          var _this = this;
          if (!this.ondata)
            err(5);
          if (this.d & 2)
            this.ondata(err(4 + (this.d & 1) * 8, 0, 1), null, false);
          else {
            var f = strToU8(file.filename), fl_1 = f.length;
            var com = file.comment, o = com && strToU8(com);
            var u = fl_1 != file.filename.length || o && com.length != o.length;
            var hl_1 = fl_1 + exfl(file.extra) + 30;
            if (fl_1 > 65535)
              this.ondata(err(11, 0, 1), null, false);
            var header = new u8(hl_1);
            wzh(header, 0, file, f, u, -1);
            var chks_1 = [header];
            var pAll_1 = function() {
              for (var _i = 0, chks_2 = chks_1; _i < chks_2.length; _i++) {
                var chk = chks_2[_i];
                _this.ondata(null, chk, false);
              }
              chks_1 = [];
            };
            var tr_1 = this.d;
            this.d = 0;
            var ind_1 = this.u.length;
            var uf_1 = mrg(file, {
              f,
              u,
              o,
              t: function() {
                if (file.terminate)
                  file.terminate();
              },
              r: function() {
                pAll_1();
                if (tr_1) {
                  var nxt = _this.u[ind_1 + 1];
                  if (nxt)
                    nxt.r();
                  else
                    _this.d = 1;
                }
                tr_1 = 1;
              }
            });
            var cl_1 = 0;
            file.ondata = function(err2, dat, final) {
              if (err2) {
                _this.ondata(err2, dat, final);
                _this.terminate();
              } else {
                cl_1 += dat.length;
                chks_1.push(dat);
                if (final) {
                  var dd = new u8(16);
                  wbytes(dd, 0, 134695760);
                  wbytes(dd, 4, file.crc);
                  wbytes(dd, 8, cl_1);
                  wbytes(dd, 12, file.size);
                  chks_1.push(dd);
                  uf_1.c = cl_1, uf_1.b = hl_1 + cl_1 + 16, uf_1.crc = file.crc, uf_1.size = file.size;
                  if (tr_1)
                    uf_1.r();
                  tr_1 = 1;
                } else if (tr_1)
                  pAll_1();
              }
            };
            this.u.push(uf_1);
          }
        };
        Zip2.prototype.end = function() {
          var _this = this;
          if (this.d & 2) {
            this.ondata(err(4 + (this.d & 1) * 8, 0, 1), null, true);
            return;
          }
          if (this.d)
            this.e();
          else
            this.u.push({
              r: function() {
                if (!(_this.d & 1))
                  return;
                _this.u.splice(-1, 1);
                _this.e();
              },
              t: function() {
              }
            });
          this.d = 3;
        };
        Zip2.prototype.e = function() {
          var bt = 0, l = 0, tl = 0;
          for (var _i = 0, _a2 = this.u; _i < _a2.length; _i++) {
            var f = _a2[_i];
            tl += 46 + f.f.length + exfl(f.extra) + (f.o ? f.o.length : 0);
          }
          var out = new u8(tl + 22);
          for (var _b2 = 0, _c = this.u; _b2 < _c.length; _b2++) {
            var f = _c[_b2];
            wzh(out, bt, f, f.f, f.u, -f.c - 2, l, f.o);
            bt += 46 + f.f.length + exfl(f.extra) + (f.o ? f.o.length : 0), l += f.b;
          }
          wzf(out, bt, this.u.length, tl, l);
          this.ondata(null, out, true);
          this.d = 2;
        };
        Zip2.prototype.terminate = function() {
          for (var _i = 0, _a2 = this.u; _i < _a2.length; _i++) {
            var f = _a2[_i];
            f.t();
          }
          this.d = 2;
        };
        return Zip2;
      })();
      exports.Zip = Zip;
      function zip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        var r = {};
        fltn(data, "", r, opts);
        var k = Object.keys(r);
        var lft = k.length, o = 0, tot = 0;
        var slft = lft, files = new Array(lft);
        var term = [];
        var tAll = function() {
          for (var i3 = 0; i3 < term.length; ++i3)
            term[i3]();
        };
        var cbd = function(a, b) {
          mt(function() {
            cb(a, b);
          });
        };
        mt(function() {
          cbd = cb;
        });
        var cbf = function() {
          var out = new u8(tot + 22), oe = o, cdl = tot - o;
          tot = 0;
          for (var i3 = 0; i3 < slft; ++i3) {
            var f = files[i3];
            try {
              var l = f.c.length;
              wzh(out, tot, f, f.f, f.u, l);
              var badd = 30 + f.f.length + exfl(f.extra);
              var loc = tot + badd;
              out.set(f.c, loc);
              wzh(out, o, f, f.f, f.u, l, tot, f.m), o += 16 + badd + (f.m ? f.m.length : 0), tot = loc + l;
            } catch (e) {
              return cbd(e, null);
            }
          }
          wzf(out, o, files.length, cdl, oe);
          cbd(null, out);
        };
        if (!lft)
          cbf();
        var _loop_1 = function(i3) {
          var fn = k[i3];
          var _a2 = r[fn], file = _a2[0], p = _a2[1];
          var c = crc(), size = file.length;
          c.p(file);
          var f = strToU8(fn), s = f.length;
          var com = p.comment, m = com && strToU8(com), ms = m && m.length;
          var exl = exfl(p.extra);
          var compression = p.level == 0 ? 0 : 8;
          var cbl = function(e, d) {
            if (e) {
              tAll();
              cbd(e, null);
            } else {
              var l = d.length;
              files[i3] = mrg(p, {
                size,
                crc: c.d(),
                c: d,
                f,
                m,
                u: s != fn.length || m && com.length != ms,
                compression
              });
              o += 30 + s + exl + l;
              tot += 76 + 2 * (s + exl) + (ms || 0) + l;
              if (!--lft)
                cbf();
            }
          };
          if (s > 65535)
            cbl(err(11, 0, 1), null);
          if (!compression)
            cbl(null, file);
          else if (size < 16e4) {
            try {
              cbl(null, deflateSync(file, p));
            } catch (e) {
              cbl(e, null);
            }
          } else
            term.push(deflate(file, p, cbl));
        };
        for (var i2 = 0; i2 < slft; ++i2) {
          _loop_1(i2);
        }
        return tAll;
      }
      function zipSync(data, opts) {
        if (!opts)
          opts = {};
        var r = {};
        var files = [];
        fltn(data, "", r, opts);
        var o = 0;
        var tot = 0;
        for (var fn in r) {
          var _a2 = r[fn], file = _a2[0], p = _a2[1];
          var compression = p.level == 0 ? 0 : 8;
          var f = strToU8(fn), s = f.length;
          var com = p.comment, m = com && strToU8(com), ms = m && m.length;
          var exl = exfl(p.extra);
          if (s > 65535)
            err(11);
          var d = compression ? deflateSync(file, p) : file, l = d.length;
          var c = crc();
          c.p(file);
          files.push(mrg(p, {
            size: file.length,
            crc: c.d(),
            c: d,
            f,
            m,
            u: s != fn.length || m && com.length != ms,
            o,
            compression
          }));
          o += 30 + s + exl + l;
          tot += 76 + 2 * (s + exl) + (ms || 0) + l;
        }
        var out = new u8(tot + 22), oe = o, cdl = tot - o;
        for (var i2 = 0; i2 < files.length; ++i2) {
          var f = files[i2];
          wzh(out, f.o, f, f.f, f.u, f.c.length);
          var badd = 30 + f.f.length + exfl(f.extra);
          out.set(f.c, f.o + badd);
          wzh(out, o, f, f.f, f.u, f.c.length, f.o, f.m), o += 16 + badd + (f.m ? f.m.length : 0);
        }
        wzf(out, o, files.length, cdl, oe);
        return out;
      }
      var UnzipPassThrough = /* @__PURE__ */ (function() {
        function UnzipPassThrough2() {
        }
        UnzipPassThrough2.prototype.push = function(chunk, final) {
          this.ondata(null, chunk, final);
        };
        UnzipPassThrough2.compression = 0;
        return UnzipPassThrough2;
      })();
      exports.UnzipPassThrough = UnzipPassThrough;
      var UnzipInflate = /* @__PURE__ */ (function() {
        function UnzipInflate2() {
          var _this = this;
          this.i = new Inflate(function(dat, final) {
            _this.ondata(null, dat, final);
          });
        }
        UnzipInflate2.prototype.push = function(chunk, final) {
          try {
            this.i.push(chunk, final);
          } catch (e) {
            this.ondata(e, null, final);
          }
        };
        UnzipInflate2.compression = 8;
        return UnzipInflate2;
      })();
      exports.UnzipInflate = UnzipInflate;
      var AsyncUnzipInflate = /* @__PURE__ */ (function() {
        function AsyncUnzipInflate2(_, sz) {
          var _this = this;
          if (sz < 32e4) {
            this.i = new Inflate(function(dat, final) {
              _this.ondata(null, dat, final);
            });
          } else {
            this.i = new AsyncInflate(function(err2, dat, final) {
              _this.ondata(err2, dat, final);
            });
            this.terminate = this.i.terminate;
          }
        }
        AsyncUnzipInflate2.prototype.push = function(chunk, final) {
          if (this.i.terminate)
            chunk = slc(chunk, 0);
          this.i.push(chunk, final);
        };
        AsyncUnzipInflate2.compression = 8;
        return AsyncUnzipInflate2;
      })();
      exports.AsyncUnzipInflate = AsyncUnzipInflate;
      var Unzip = /* @__PURE__ */ (function() {
        function Unzip2(cb) {
          this.onfile = cb;
          this.k = [];
          this.o = {
            0: UnzipPassThrough
          };
          this.p = et;
        }
        Unzip2.prototype.push = function(chunk, final) {
          var _this = this;
          if (!this.onfile)
            err(5);
          if (!this.p)
            err(4);
          if (this.c > 0) {
            var len = Math.min(this.c, chunk.length);
            var toAdd = chunk.subarray(0, len);
            this.c -= len;
            if (this.d)
              this.d.push(toAdd, !this.c);
            else
              this.k[0].push(toAdd);
            chunk = chunk.subarray(len);
            if (chunk.length)
              return this.push(chunk, final);
          } else {
            var f = 0, i2 = 0, is = void 0, buf = void 0;
            if (!this.p.length)
              buf = chunk;
            else if (!chunk.length)
              buf = this.p;
            else {
              buf = new u8(this.p.length + chunk.length);
              buf.set(this.p), buf.set(chunk, this.p.length);
            }
            var l = buf.length, oc = this.c, add = oc && this.d;
            var _loop_2 = function() {
              var sig = b4(buf, i2);
              if (sig == 67324752) {
                f = 1, is = i2;
                this_1.d = null;
                this_1.c = 0;
                var bf = b2(buf, i2 + 6), cmp_1 = b2(buf, i2 + 8), u = bf & 2048, dd = bf & 8, fnl = b2(buf, i2 + 26), es = b2(buf, i2 + 28);
                if (l > i2 + 30 + fnl + es) {
                  var chks_3 = [];
                  this_1.k.unshift(chks_3);
                  f = 2;
                  var lsc = b4(buf, i2 + 18), lsu = b4(buf, i2 + 22);
                  var fn_1 = strFromU8(buf.subarray(i2 + 30, i2 += 30 + fnl), !u);
                  var _a2 = z64hs(buf, i2, es, 2, lsc, lsu, 0), sc_1 = _a2[0], su_1 = _a2[1], z64 = _a2[3];
                  if (dd)
                    sc_1 = -1 - z64;
                  i2 += es;
                  this_1.c = sc_1;
                  var d_1;
                  var file_1 = {
                    name: fn_1,
                    compression: cmp_1,
                    start: function() {
                      if (!file_1.ondata)
                        err(5);
                      if (!sc_1)
                        file_1.ondata(null, et, true);
                      else {
                        var ctr = _this.o[cmp_1];
                        if (!ctr)
                          file_1.ondata(err(14, "unknown compression type " + cmp_1, 1), null, false);
                        d_1 = sc_1 < 0 ? new ctr(fn_1) : new ctr(fn_1, sc_1, su_1);
                        d_1.ondata = function(err2, dat3, final2) {
                          file_1.ondata(err2, dat3, final2);
                        };
                        for (var _i = 0, chks_4 = chks_3; _i < chks_4.length; _i++) {
                          var dat2 = chks_4[_i];
                          d_1.push(dat2, false);
                        }
                        if (_this.k[0] == chks_3 && _this.c)
                          _this.d = d_1;
                        else
                          d_1.push(et, true);
                      }
                    },
                    terminate: function() {
                      if (d_1 && d_1.terminate)
                        d_1.terminate();
                    }
                  };
                  if (sc_1 >= 0)
                    file_1.size = sc_1, file_1.originalSize = su_1;
                  this_1.onfile(file_1);
                }
                return "break";
              } else if (oc) {
                if (sig == 134695760) {
                  is = i2 += 12 + (oc == -2 && 8), f = 3, this_1.c = 0;
                  return "break";
                } else if (sig == 33639248) {
                  is = i2 -= 4, f = 3, this_1.c = 0;
                  return "break";
                }
              }
            };
            var this_1 = this;
            for (; i2 < l - 4; ++i2) {
              var state_1 = _loop_2();
              if (state_1 === "break")
                break;
            }
            this.p = et;
            if (oc < 0) {
              var dat = f ? buf.subarray(0, is - 12 - (oc == -2 && 8) - (b4(buf, is - 16) == 134695760 && 4)) : buf.subarray(0, i2);
              if (add)
                add.push(dat, !!f);
              else
                this.k[+(f == 2)].push(dat);
            }
            if (f & 2)
              return this.push(buf.subarray(i2), final);
            this.p = buf.subarray(i2);
          }
          if (final) {
            if (this.c)
              err(13);
            this.p = null;
          }
        };
        Unzip2.prototype.register = function(decoder) {
          this.o[decoder.compression] = decoder;
        };
        return Unzip2;
      })();
      exports.Unzip = Unzip;
      var mt = typeof queueMicrotask == "function" ? queueMicrotask : typeof setTimeout == "function" ? setTimeout : function(fn) {
        fn();
      };
      function unzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        var term = [];
        var tAll = function() {
          for (var i3 = 0; i3 < term.length; ++i3)
            term[i3]();
        };
        var files = {};
        var cbd = function(a, b) {
          mt(function() {
            cb(a, b);
          });
        };
        mt(function() {
          cbd = cb;
        });
        var e = data.length - 22;
        for (; b4(data, e) != 101010256; --e) {
          if (!e || data.length - e > 65558) {
            cbd(err(13, 0, 1), null);
            return tAll;
          }
        }
        ;
        var lft = b2(data, e + 8);
        if (lft) {
          var c = lft;
          var o = b4(data, e + 16);
          var z = b4(data, e - 20) == 117853008;
          if (z) {
            var ze = b4(data, e - 12);
            z = b4(data, ze) == 101075792;
            if (z) {
              c = lft = b4(data, ze + 32);
              o = b4(data, ze + 48);
            }
          }
          var fltr = opts && opts.filter;
          var _loop_3 = function(i3) {
            var _a2 = zh(data, o, z), c_1 = _a2[0], sc = _a2[1], su = _a2[2], fn = _a2[3], no = _a2[4], off = _a2[5], b = slzh(data, off);
            o = no;
            var cbl = function(e2, d) {
              if (e2) {
                tAll();
                cbd(e2, null);
              } else {
                if (d)
                  files[fn] = d;
                if (!--lft)
                  cbd(null, files);
              }
            };
            if (!fltr || fltr({
              name: fn,
              size: sc,
              originalSize: su,
              compression: c_1
            })) {
              if (!c_1)
                cbl(null, slc(data, b, b + sc));
              else if (c_1 == 8) {
                var infl = data.subarray(b, b + sc);
                if (su < 524288 || sc > 0.8 * su) {
                  try {
                    cbl(null, inflateSync(infl, { out: new u8(su) }));
                  } catch (e2) {
                    cbl(e2, null);
                  }
                } else
                  term.push(inflate(infl, { size: su }, cbl));
              } else
                cbl(err(14, "unknown compression type " + c_1, 1), null);
            } else
              cbl(null, null);
          };
          for (var i2 = 0; i2 < c; ++i2) {
            _loop_3(i2);
          }
        } else
          cbd(null, {});
        return tAll;
      }
      function unzipSync(data, opts) {
        var files = {};
        var e = data.length - 22;
        for (; b4(data, e) != 101010256; --e) {
          if (!e || data.length - e > 65558)
            err(13);
        }
        ;
        var c = b2(data, e + 8);
        if (!c)
          return {};
        var o = b4(data, e + 16);
        var z = b4(data, e - 20) == 117853008;
        if (z) {
          var ze = b4(data, e - 12);
          z = b4(data, ze) == 101075792;
          if (z) {
            c = b4(data, ze + 32);
            o = b4(data, ze + 48);
          }
        }
        var fltr = opts && opts.filter;
        for (var i2 = 0; i2 < c; ++i2) {
          var _a2 = zh(data, o, z), c_2 = _a2[0], sc = _a2[1], su = _a2[2], fn = _a2[3], no = _a2[4], off = _a2[5], b = slzh(data, off);
          o = no;
          if (!fltr || fltr({
            name: fn,
            size: sc,
            originalSize: su,
            compression: c_2
          })) {
            if (!c_2)
              files[fn] = slc(data, b, b + sc);
            else if (c_2 == 8)
              files[fn] = inflateSync(data.subarray(b, b + sc), { out: new u8(su) });
            else
              err(14, "unknown compression type " + c_2);
          }
        }
        return files;
      }
    }
  });

  // work/native-build/node_modules/.pnpm/@bb-studio+exr@0.1.2/node_modules/@bb-studio/exr/dist/index.cjs
  var require_dist = __commonJS({
    "work/native-build/node_modules/.pnpm/@bb-studio+exr@0.1.2/node_modules/@bb-studio/exr/dist/index.cjs"(exports, module) {
      "use strict";
      var __defProp2 = Object.defineProperty;
      var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
      var __getOwnPropNames2 = Object.getOwnPropertyNames;
      var __hasOwnProp = Object.prototype.hasOwnProperty;
      var __export = (target, all) => {
        for (var name in all)
          __defProp2(target, name, { get: all[name], enumerable: true });
      };
      var __copyProps = (to, from, except, desc) => {
        if (from && typeof from === "object" || typeof from === "function") {
          for (let key of __getOwnPropNames2(from))
            if (!__hasOwnProp.call(to, key) && key !== except)
              __defProp2(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
        }
        return to;
      };
      var __toCommonJS = (mod) => __copyProps(__defProp2({}, "__esModule", { value: true }), mod);
      var index_exports = {};
      __export(index_exports, {
        EXR_EVENT_CODES: () => EXR_EVENT_CODES,
        ExrError: () => ExrError,
        decodeExrPart: () => decodeExrPart,
        isExrError: () => isExrError,
        parseExr: () => parseExr,
        parseExrStructure: () => parseExrStructure,
        readExr: () => readExr,
        toArrayBuffer: () => toArrayBuffer,
        writeExr: () => writeExr
      });
      module.exports = __toCommonJS(index_exports);
      var EXR_EVENT_CODES = [
        "parse.magic.invalid",
        "parse.magic.ok",
        "parse.version.ok",
        "parse.part.ok",
        "parse.complete",
        "decode.setup",
        "decode.offsets.read",
        "decode.chunk.part_mismatch",
        "decode.chunk.trailing_bytes",
        "decode.complete",
        "encode.setup",
        "encode.part.complete",
        "encode.complete"
      ];
      var ExrError = class extends Error {
        constructor(code, message, details) {
          super(message);
          __publicField(this, "code");
          __publicField(this, "details");
          this.name = "ExrError";
          this.code = code;
          this.details = details;
        }
      };
      function isExrError(value) {
        return value instanceof ExrError;
      }
      function toArrayBuffer(input) {
        if (input instanceof ArrayBuffer) {
          return input;
        }
        const output = new Uint8Array(input.byteLength);
        output.set(input);
        return output.buffer;
      }
      var EXR_MAGIC = 20000630;
      var COMPRESSION_NAMES = {
        0: "NO_COMPRESSION",
        1: "RLE_COMPRESSION",
        2: "ZIPS_COMPRESSION",
        3: "ZIP_COMPRESSION",
        4: "PIZ_COMPRESSION",
        5: "PXR24_COMPRESSION",
        6: "B44_COMPRESSION",
        7: "B44A_COMPRESSION",
        8: "DWAA_COMPRESSION",
        9: "DWAB_COMPRESSION"
      };
      function nowMs() {
        return typeof performance !== "undefined" ? performance.now() : Date.now();
      }
      var BinaryReader = class {
        constructor(buffer) {
          __publicField(this, "view");
          __publicField(this, "offset", 0);
          this.buffer = buffer;
          this.view = new DataView(buffer);
        }
        get byteLength() {
          return this.view.byteLength;
        }
        ensureAvailable(count, code, context) {
          if (count < 0 || this.offset + count > this.view.byteLength) {
            throw new ExrError("TRUNCATED_FILE", `Unexpected EOF while reading ${context}.`, {
              code,
              offset: this.offset,
              requested: count,
              size: this.view.byteLength
            });
          }
        }
        peekUint8() {
          this.ensureAvailable(1, "peek_u8", "byte");
          return this.view.getUint8(this.offset);
        }
        readUint8() {
          this.ensureAvailable(1, "u8", "byte");
          const value = this.view.getUint8(this.offset);
          this.offset += 1;
          return value;
        }
        readInt32() {
          this.ensureAvailable(4, "i32", "int32");
          const value = this.view.getInt32(this.offset, true);
          this.offset += 4;
          return value;
        }
        readUint32() {
          this.ensureAvailable(4, "u32", "uint32");
          const value = this.view.getUint32(this.offset, true);
          this.offset += 4;
          return value;
        }
        readFloat32() {
          this.ensureAvailable(4, "f32", "float32");
          const value = this.view.getFloat32(this.offset, true);
          this.offset += 4;
          return value;
        }
        readCString(context) {
          let value = "";
          while (this.offset < this.view.byteLength) {
            const ch = this.readUint8();
            if (ch === 0) return value;
            value += String.fromCharCode(ch);
          }
          throw new ExrError("TRUNCATED_FILE", `Unterminated string while reading ${context}.`, {
            offset: this.offset
          });
        }
        readCStringWithin(limit, context) {
          if (limit < this.offset || limit > this.view.byteLength) {
            throw new ExrError("MALFORMED_HEADER", `Invalid bounded read while parsing ${context}.`, {
              offset: this.offset,
              limit
            });
          }
          let value = "";
          while (this.offset < limit) {
            const ch = this.readUint8();
            if (ch === 0) return value;
            value += String.fromCharCode(ch);
          }
          throw new ExrError("MALFORMED_HEADER", `Unterminated string while reading ${context}.`, {
            offset: this.offset,
            limit
          });
        }
        skip(count, context) {
          this.ensureAvailable(count, "skip", context);
          this.offset += count;
        }
      };
      function emit(onEvent, event) {
        onEvent?.(event);
      }
      function ensureExactAttributeSize(name, type, size, expected) {
        if (size !== expected) {
          throw new ExrError("MALFORMED_HEADER", `Invalid ${type} attribute size for ${name}.`, {
            attribute: name,
            expected,
            actual: size
          });
        }
      }
      function parsePartHeader(reader, index) {
        if (reader.peekUint8() === 0) {
          return null;
        }
        const attributes = {};
        const channels = [];
        while (reader.offset < reader.byteLength) {
          const name = reader.readCString("attribute name");
          if (name === "") {
            break;
          }
          const type = reader.readCString(`attribute type for ${name}`);
          const size = reader.readInt32();
          if (size < 0) {
            throw new ExrError("MALFORMED_HEADER", `Negative attribute size for ${name}.`, {
              attribute: name,
              size
            });
          }
          const valueStart = reader.offset;
          reader.ensureAvailable(size, "attribute_size", `attribute payload for ${name}`);
          let value;
          if (type === "chlist") {
            const channelEnd = valueStart + size;
            let sawChannelListTerminator = false;
            while (reader.offset < channelEnd) {
              const channelName = reader.readCStringWithin(channelEnd, "channel name");
              if (channelName === "") {
                sawChannelListTerminator = true;
                break;
              }
              if (reader.offset + 16 > channelEnd) {
                throw new ExrError("MALFORMED_HEADER", `Truncated channel record for ${channelName}.`, {
                  attribute: name,
                  channel: channelName,
                  offset: reader.offset,
                  channelEnd
                });
              }
              const pixelType = reader.readInt32();
              const pLinear = reader.readUint8();
              reader.skip(3, "channel reserved bytes");
              const xSampling = reader.readInt32();
              const ySampling = reader.readInt32();
              channels.push({
                name: channelName,
                pixelType,
                pLinear,
                xSampling,
                ySampling
              });
            }
            if (!sawChannelListTerminator) {
              throw new ExrError("MALFORMED_HEADER", "Channel list payload is missing terminator.", {
                attribute: name,
                size
              });
            }
            if (reader.offset !== channelEnd) {
              throw new ExrError("MALFORMED_HEADER", "Channel list payload had trailing bytes.", {
                attribute: name,
                offset: reader.offset,
                expectedEnd: channelEnd
              });
            }
            value = `(${channels.length} channels)`;
          } else if (type === "compression") {
            ensureExactAttributeSize(name, type, size, 1);
            value = reader.readUint8();
          } else if (type === "box2i") {
            ensureExactAttributeSize(name, type, size, 16);
            value = {
              xMin: reader.readInt32(),
              yMin: reader.readInt32(),
              xMax: reader.readInt32(),
              yMax: reader.readInt32()
            };
          } else if (type === "string") {
            let stringValue = "";
            for (let i = 0; i < size; i++) {
              const charCode = reader.readUint8();
              if (charCode === 0) break;
              stringValue += String.fromCharCode(charCode);
            }
            value = stringValue;
          } else if (type === "int") {
            ensureExactAttributeSize(name, type, size, 4);
            value = reader.readInt32();
          } else if (type === "float") {
            ensureExactAttributeSize(name, type, size, 4);
            value = reader.readFloat32();
          } else if (type === "chromaticities") {
            ensureExactAttributeSize(name, type, size, 32);
            value = {
              redX: reader.readFloat32(),
              redY: reader.readFloat32(),
              greenX: reader.readFloat32(),
              greenY: reader.readFloat32(),
              blueX: reader.readFloat32(),
              blueY: reader.readFloat32(),
              whiteX: reader.readFloat32(),
              whiteY: reader.readFloat32()
            };
          } else {
            reader.skip(size, `unknown attribute ${name}`);
            value = `<${type} data>`;
          }
          reader.offset = valueStart + size;
          attributes[name] = value;
        }
        return {
          id: index,
          attributes,
          channels,
          dataWindow: attributes.dataWindow,
          displayWindow: attributes.displayWindow,
          compression: attributes.compression,
          type: attributes.type
        };
      }
      function parseExrStructure(bufferInput, options = {}) {
        const onEvent = options.onEvent;
        const t0 = nowMs();
        const buffer = toArrayBuffer(bufferInput);
        if (buffer.byteLength < 8) {
          throw new ExrError("BUFFER_TOO_SMALL", "Buffer is too small to be an EXR file.", {
            size: buffer.byteLength
          });
        }
        const reader = new BinaryReader(buffer);
        const tMagic = nowMs();
        const magic = reader.readUint32();
        if (magic !== EXR_MAGIC) {
          emit(onEvent, {
            phase: "parse",
            level: "error",
            code: "parse.magic.invalid",
            message: "Invalid EXR magic number.",
            metrics: {
              expected: `0x${EXR_MAGIC.toString(16)}`,
              actual: `0x${magic.toString(16)}`
            }
          });
          throw new ExrError("INVALID_MAGIC", "Invalid EXR magic number.", {
            expected: EXR_MAGIC,
            actual: magic
          });
        }
        emit(onEvent, {
          phase: "parse",
          level: "info",
          code: "parse.magic.ok",
          message: "Parsed EXR magic number.",
          metrics: {
            ms: (nowMs() - tMagic).toFixed(3),
            magic: `0x${EXR_MAGIC.toString(16)}`
          }
        });
        const tVersion = nowMs();
        const versionField = reader.readUint32();
        const version = versionField & 255;
        const flags = versionField >> 8;
        const isMultipart = (flags & 16) !== 0;
        emit(onEvent, {
          phase: "parse",
          level: "info",
          code: "parse.version.ok",
          message: "Parsed EXR version and flags.",
          metrics: {
            ms: (nowMs() - tVersion).toFixed(3),
            version,
            flags,
            multipart: isMultipart ? 1 : 0
          }
        });
        const parts = [];
        let partIndex = 0;
        while (reader.offset < reader.byteLength) {
          const tHeader = nowMs();
          const part = parsePartHeader(reader, partIndex);
          if (!part) {
            if (isMultipart) {
              reader.skip(1, "multipart header terminator");
            }
            break;
          }
          parts.push(part);
          emit(onEvent, {
            phase: "parse",
            level: "info",
            code: "parse.part.ok",
            message: `Parsed part ${part.id} header.`,
            metrics: {
              ms: (nowMs() - tHeader).toFixed(3),
              partId: part.id,
              channels: part.channels.length,
              compression: COMPRESSION_NAMES[part.compression ?? -1] || "UNKNOWN"
            }
          });
          partIndex += 1;
          if (!isMultipart) {
            break;
          }
          if (reader.offset >= reader.byteLength) {
            throw new ExrError("TRUNCATED_FILE", "Unexpected EOF while reading multipart headers.", {
              offset: reader.offset
            });
          }
          if (reader.peekUint8() === 0) {
            reader.skip(1, "multipart headers terminator");
            break;
          }
        }
        if (parts.length === 0) {
          throw new ExrError("MALFORMED_HEADER", "No EXR headers were parsed.", {
            offset: reader.offset
          });
        }
        const structure = {
          magic,
          version,
          flags,
          isMultipart,
          parts,
          headerEndOffset: reader.offset
        };
        emit(onEvent, {
          phase: "parse",
          level: "info",
          code: "parse.complete",
          message: "EXR structure parsed.",
          metrics: {
            ms: (nowMs() - t0).toFixed(3),
            parts: parts.length,
            headerEndOffset: structure.headerEndOffset
          }
        });
        return structure;
      }
      var parseExr = parseExrStructure;
      function createHalfToFloatTable() {
        const exponentTable = new Uint32Array(64);
        const offsetTable = new Uint32Array(64);
        const mantissaTable = new Uint32Array(2048);
        const table = new Float32Array(65536);
        exponentTable[0] = 0;
        for (let i = 1; i < 31; i++) {
          exponentTable[i] = i << 23;
        }
        exponentTable[31] = 1199570944;
        exponentTable[32] = 2147483648;
        for (let i = 33; i < 63; i++) {
          exponentTable[i] = 2147483648 + (i - 32 << 23);
        }
        exponentTable[63] = 3347054592;
        offsetTable[0] = 0;
        for (let i = 1; i < 64; i++) {
          offsetTable[i] = i === 32 ? 0 : 1024;
        }
        mantissaTable[0] = 0;
        for (let i = 1; i < 1024; i++) {
          let m = i << 13;
          let e = 0;
          while ((m & 8388608) === 0) {
            e -= 8388608;
            m <<= 1;
          }
          m &= ~8388608;
          e += 947912704;
          mantissaTable[i] = m | e;
        }
        for (let i = 1024; i < 2048; i++) {
          mantissaTable[i] = 939524096 + (i - 1024 << 13);
        }
        const scratch = new ArrayBuffer(4);
        const floatView2 = new Float32Array(scratch);
        const uintView2 = new Uint32Array(scratch);
        for (let h = 0; h < 65536; h++) {
          const offset = offsetTable[h >> 10];
          const mantissa = mantissaTable[offset + (h & 1023)];
          const exponent = exponentTable[h >> 10];
          uintView2[0] = mantissa + exponent;
          table[h] = floatView2[0];
        }
        return table;
      }
      var HALF_TO_FLOAT_TABLE = createHalfToFloatTable();
      function float16ToFloat32(h) {
        return HALF_TO_FLOAT_TABLE[h & 65535];
      }
      function float32ToFloat16(value) {
        if (Object.is(value, 0)) return 0;
        const floatView2 = new Float32Array(1);
        const intView = new Uint32Array(floatView2.buffer);
        floatView2[0] = value;
        const bits = intView[0];
        const sign = bits >>> 16 & 32768;
        const exponent = (bits >>> 23 & 255) - 127 + 15;
        const mantissa = bits & 8388607;
        if (exponent <= 0) {
          if (exponent < -10) return sign;
          const shiftedMantissa = (mantissa | 8388608) >> 1 - exponent;
          return sign | shiftedMantissa + 4096 >> 13;
        }
        if (exponent >= 31) {
          return sign | 31744;
        }
        return sign | exponent << 10 | mantissa + 4096 >> 13;
      }
      var HALF_VALUES_PER_BLOCK = 16;
      var B44_BLOCK_SIZE = 14;
      var B44A_BLOCK_SIZE = 3;
      var B44A_MARKER_THRESHOLD = 13 << 2;
      var floatScratch = new ArrayBuffer(4);
      var floatView = new Float32Array(floatScratch);
      var uintView = new Uint32Array(floatScratch);
      var b44ToLinearTable = null;
      function modulo(value, base) {
        const result = value % base;
        return result < 0 ? result + base : result;
      }
      function firstSampleCoordinate(min, sampling) {
        if (sampling <= 1) return min;
        const remainder = modulo(min, sampling);
        return remainder === 0 ? min : min + (sampling - remainder);
      }
      function countSamplesInRange(min, max, sampling) {
        if (sampling <= 0 || max < min) return 0;
        const first = firstSampleCoordinate(min, sampling);
        if (first > max) return 0;
        return Math.floor((max - first) / sampling) + 1;
      }
      function isSampledCoordinate(value, firstSample, sampling) {
        if (sampling <= 1) return true;
        if (value < firstSample) return false;
        return (value - firstSample) % sampling === 0;
      }
      function firstSampleInRange(min, max, sampleOrigin, sampling) {
        if (max < min) return null;
        if (sampling <= 1) return min;
        const delta = min - sampleOrigin;
        const remainder = modulo(delta, sampling);
        const first = remainder === 0 ? min : min + (sampling - remainder);
        return first <= max ? first : null;
      }
      function float32ToFloat162(value) {
        if (Object.is(value, -0)) return 32768;
        if (Object.is(value, 0)) return 0;
        if (!Number.isFinite(value)) {
          if (Number.isNaN(value)) return 32256;
          return value < 0 ? 64512 : 31744;
        }
        floatView[0] = value;
        const bits = uintView[0];
        const sign = bits >>> 16 & 32768;
        const exponent = (bits >>> 23 & 255) - 127 + 15;
        const mantissa = bits & 8388607;
        if (exponent <= 0) {
          if (exponent < -10) return sign;
          const m = (mantissa | 8388608) >> 1 - exponent;
          return sign | m + 4096 >> 13;
        }
        if (exponent >= 31) {
          return sign | 31744;
        }
        return sign | exponent << 10 | mantissa + 4096 >> 13;
      }
      function convertB44ToLinear(value) {
        if ((value & 31744) === 31744) return 0;
        if (value > 32768) return 0;
        const floatValue = float16ToFloat32(value);
        const converted = 8 * Math.log(floatValue);
        return float32ToFloat162(converted);
      }
      function getB44ToLinearTable() {
        if (b44ToLinearTable) {
          return b44ToLinearTable;
        }
        const table = new Uint16Array(1 << 16);
        for (let i = 0; i < table.length; i++) {
          table[i] = convertB44ToLinear(i);
        }
        b44ToLinearTable = table;
        return table;
      }
      function unpack14(source, offset, out) {
        const shift = source[offset + 2] >> 2;
        const bias = 32 << shift;
        out[0] = source[offset] << 8 | source[offset + 1];
        out[4] = out[0] + ((((source[offset + 2] << 4 | source[offset + 3] >> 4) & 63) << shift) - bias) & 65535;
        out[8] = out[4] + ((((source[offset + 3] << 2 | source[offset + 4] >> 6) & 63) << shift) - bias) & 65535;
        out[12] = out[8] + (((source[offset + 4] & 63) << shift) - bias) & 65535;
        out[1] = out[0] + ((source[offset + 5] >> 2 << shift) - bias) & 65535;
        out[5] = out[4] + ((((source[offset + 5] << 4 | source[offset + 6] >> 4) & 63) << shift) - bias) & 65535;
        out[9] = out[8] + ((((source[offset + 6] << 2 | source[offset + 7] >> 6) & 63) << shift) - bias) & 65535;
        out[13] = out[12] + (((source[offset + 7] & 63) << shift) - bias) & 65535;
        out[2] = out[1] + ((source[offset + 8] >> 2 << shift) - bias) & 65535;
        out[6] = out[5] + ((((source[offset + 8] << 4 | source[offset + 9] >> 4) & 63) << shift) - bias) & 65535;
        out[10] = out[9] + ((((source[offset + 9] << 2 | source[offset + 10] >> 6) & 63) << shift) - bias) & 65535;
        out[14] = out[13] + (((source[offset + 10] & 63) << shift) - bias) & 65535;
        out[3] = out[2] + ((source[offset + 11] >> 2 << shift) - bias) & 65535;
        out[7] = out[6] + ((((source[offset + 11] << 4 | source[offset + 12] >> 4) & 63) << shift) - bias) & 65535;
        out[11] = out[10] + ((((source[offset + 12] << 2 | source[offset + 13] >> 6) & 63) << shift) - bias) & 65535;
        out[15] = out[14] + (((source[offset + 13] & 63) << shift) - bias) & 65535;
        for (let i = 0; i < HALF_VALUES_PER_BLOCK; i++) {
          const value = out[i];
          out[i] = (value & 32768) !== 0 ? value & 32767 : ~value & 65535;
        }
      }
      function unpack3(source, offset, out) {
        let value = source[offset] << 8 | source[offset + 1];
        value = (value & 32768) !== 0 ? value & 32767 : ~value & 65535;
        out.fill(value);
      }
      function buildChannelLayouts(context) {
        const part = context.part;
        const dataWindow = part.dataWindow;
        if (!dataWindow) {
          throw new Error("B44 decode requires part dataWindow.");
        }
        const chunkStart = context.chunkY;
        const chunkEnd = context.chunkY + context.linesInChunk - 1;
        const layouts = [];
        for (const channel of part.channels) {
          const xSampling = channel.xSampling > 0 ? channel.xSampling : 1;
          const ySampling = channel.ySampling > 0 ? channel.ySampling : 1;
          const sampleOriginY = firstSampleCoordinate(dataWindow.yMin, ySampling);
          const sampledWidth = countSamplesInRange(dataWindow.xMin, dataWindow.xMax, xSampling);
          const bytesPerSample = channel.pixelType === 1 ? 2 : 4;
          const visibleStart = Math.max(chunkStart, dataWindow.yMin);
          const visibleEnd = Math.min(chunkEnd, dataWindow.yMax);
          let sampledRows = 0;
          let firstChunkSampleY = -1;
          if (visibleEnd >= visibleStart) {
            const first = firstSampleInRange(visibleStart, visibleEnd, sampleOriginY, ySampling);
            if (first !== null) {
              firstChunkSampleY = first;
              sampledRows = Math.floor((visibleEnd - first) / ySampling) + 1;
            }
          }
          const planeSize = sampledWidth * sampledRows * bytesPerSample;
          layouts.push({
            channel,
            bytesPerSample,
            sampledWidth,
            sampledRows,
            sampleOriginY,
            ySampling,
            firstChunkSampleY,
            plane: new Uint8Array(planeSize)
          });
        }
        return layouts;
      }
      function decodeB44Block(context) {
        try {
          const part = context.part;
          const dataWindow = part.dataWindow;
          if (!dataWindow) {
            throw new Error("B44 decode requires part dataWindow.");
          }
          const source = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
          const layouts = buildChannelLayouts(context);
          const halfBlock = new Uint16Array(HALF_VALUES_PER_BLOCK);
          const chunkStart = context.chunkY;
          const chunkEnd = context.chunkY + context.linesInChunk - 1;
          let sourceCursor = 0;
          for (const layout of layouts) {
            if (layout.plane.length === 0) {
              continue;
            }
            if (layout.channel.pixelType !== 1) {
              if (sourceCursor + layout.plane.length > source.length) {
                throw new Error("Truncated B44 payload for non-HALF channel data.");
              }
              layout.plane.set(source.subarray(sourceCursor, sourceCursor + layout.plane.length));
              sourceCursor += layout.plane.length;
              continue;
            }
            const blocksY = Math.ceil(layout.sampledRows / 4);
            const blocksX = Math.ceil(layout.sampledWidth / 4);
            const applyPLinear = layout.channel.pLinear !== 0;
            const toLinearTable = applyPLinear ? getB44ToLinearTable() : null;
            for (let blockY = 0; blockY < blocksY; blockY++) {
              const rowBase = blockY * 4;
              const rowsInBlock = Math.min(4, layout.sampledRows - rowBase);
              for (let blockX = 0; blockX < blocksX; blockX++) {
                const colBase = blockX * 4;
                const colsInBlock = Math.min(4, layout.sampledWidth - colBase);
                if (sourceCursor + B44A_BLOCK_SIZE > source.length) {
                  throw new Error("Truncated B44 payload while reading block header.");
                }
                if (source[sourceCursor + 2] >= B44A_MARKER_THRESHOLD) {
                  unpack3(source, sourceCursor, halfBlock);
                  sourceCursor += B44A_BLOCK_SIZE;
                } else {
                  if (sourceCursor + B44_BLOCK_SIZE > source.length) {
                    throw new Error("Truncated B44 payload while reading 14-byte block.");
                  }
                  unpack14(source, sourceCursor, halfBlock);
                  sourceCursor += B44_BLOCK_SIZE;
                }
                if (toLinearTable) {
                  for (let i = 0; i < HALF_VALUES_PER_BLOCK; i++) {
                    halfBlock[i] = toLinearTable[halfBlock[i]];
                  }
                }
                for (let row = 0; row < rowsInBlock; row++) {
                  const rowIndex = rowBase + row;
                  const rowOffset = rowIndex * layout.sampledWidth;
                  const srcRowOffset = row * 4;
                  for (let col = 0; col < colsInBlock; col++) {
                    const dstIndex = (rowOffset + colBase + col) * 2;
                    const value = halfBlock[srcRowOffset + col];
                    layout.plane[dstIndex] = value & 255;
                    layout.plane[dstIndex + 1] = value >> 8;
                  }
                }
              }
            }
          }
          const outputSize = layouts.reduce((total, layout) => total + layout.plane.length, 0);
          const output = new Uint8Array(outputSize);
          let outputCursor = 0;
          for (let y = chunkStart; y <= chunkEnd; y++) {
            if (y < dataWindow.yMin || y > dataWindow.yMax) {
              continue;
            }
            for (const layout of layouts) {
              if (layout.sampledRows === 0 || layout.sampledWidth === 0) {
                continue;
              }
              if (!isSampledCoordinate(y, layout.sampleOriginY, layout.ySampling)) {
                continue;
              }
              if (layout.firstChunkSampleY < 0 || y < layout.firstChunkSampleY) {
                continue;
              }
              const sampledRow = Math.floor((y - layout.firstChunkSampleY) / layout.ySampling);
              if (sampledRow < 0 || sampledRow >= layout.sampledRows) {
                continue;
              }
              const rowByteLength = layout.sampledWidth * layout.bytesPerSample;
              const rowOffset = sampledRow * rowByteLength;
              output.set(layout.plane.subarray(rowOffset, rowOffset + rowByteLength), outputCursor);
              outputCursor += rowByteLength;
            }
          }
          if (outputCursor !== output.length) {
            throw new Error("B44 row packing produced an unexpected output size.");
          }
          return output;
        } catch {
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress B44/B44A chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize
          });
        }
      }
      var import_fflate = require_browser();
      var HUF_ENCBITS = 16;
      var HUF_DECBITS = 14;
      var HUF_ENCSIZE = (1 << HUF_ENCBITS) + 1;
      var HUF_DECSIZE = 1 << HUF_DECBITS;
      var HUF_DECMASK = HUF_DECSIZE - 1;
      var SHORT_ZEROCODE_RUN = 59;
      var LONG_ZEROCODE_RUN = 63;
      var SHORTEST_LONG_RUN = 2 + LONG_ZEROCODE_RUN - SHORT_ZEROCODE_RUN;
      var INT16_SIZE = 2;
      var STATIC_HUFFMAN = 0;
      var DEFLATE = 1;
      var UNKNOWN = 0;
      var LOSSY_DCT = 1;
      var RLE = 2;
      var LOG_BASE = Math.pow(2.7182818, 2.2);
      var TEXT_DECODER = new TextDecoder();
      var DCT_A = 0.5 * Math.cos(Math.PI / 4);
      var DCT_B = 0.5 * Math.cos(Math.PI / 16);
      var DCT_C = 0.5 * Math.cos(Math.PI / 8);
      var DCT_D = 0.5 * Math.cos(3 * Math.PI / 16);
      var DCT_E = 0.5 * Math.cos(5 * Math.PI / 16);
      var DCT_F = 0.5 * Math.cos(3 * Math.PI / 8);
      var DCT_G = 0.5 * Math.cos(7 * Math.PI / 16);
      var FLOAT32_TO_FLOAT16_SCRATCH = new ArrayBuffer(4);
      var FLOAT32_TO_FLOAT16_FLOAT_VIEW = new Float32Array(FLOAT32_TO_FLOAT16_SCRATCH);
      var FLOAT32_TO_FLOAT16_INT_VIEW = new Uint32Array(FLOAT32_TO_FLOAT16_SCRATCH);
      var LEGACY_DWA_RULES = [
        { name: "r", compression: LOSSY_DCT, pixelType: 1, index: 0, caseInsensitive: true },
        { name: "r", compression: LOSSY_DCT, pixelType: 2, index: 0, caseInsensitive: true },
        { name: "red", compression: LOSSY_DCT, pixelType: 1, index: 0, caseInsensitive: true },
        { name: "red", compression: LOSSY_DCT, pixelType: 2, index: 0, caseInsensitive: true },
        { name: "g", compression: LOSSY_DCT, pixelType: 1, index: 1, caseInsensitive: true },
        { name: "g", compression: LOSSY_DCT, pixelType: 2, index: 1, caseInsensitive: true },
        { name: "grn", compression: LOSSY_DCT, pixelType: 1, index: 1, caseInsensitive: true },
        { name: "grn", compression: LOSSY_DCT, pixelType: 2, index: 1, caseInsensitive: true },
        { name: "green", compression: LOSSY_DCT, pixelType: 1, index: 1, caseInsensitive: true },
        { name: "green", compression: LOSSY_DCT, pixelType: 2, index: 1, caseInsensitive: true },
        { name: "b", compression: LOSSY_DCT, pixelType: 1, index: 2, caseInsensitive: true },
        { name: "b", compression: LOSSY_DCT, pixelType: 2, index: 2, caseInsensitive: true },
        { name: "blu", compression: LOSSY_DCT, pixelType: 1, index: 2, caseInsensitive: true },
        { name: "blu", compression: LOSSY_DCT, pixelType: 2, index: 2, caseInsensitive: true },
        { name: "blue", compression: LOSSY_DCT, pixelType: 1, index: 2, caseInsensitive: true },
        { name: "blue", compression: LOSSY_DCT, pixelType: 2, index: 2, caseInsensitive: true },
        { name: "y", compression: LOSSY_DCT, pixelType: 1, index: -1, caseInsensitive: true },
        { name: "y", compression: LOSSY_DCT, pixelType: 2, index: -1, caseInsensitive: true },
        { name: "by", compression: LOSSY_DCT, pixelType: 1, index: -1, caseInsensitive: true },
        { name: "by", compression: LOSSY_DCT, pixelType: 2, index: -1, caseInsensitive: true },
        { name: "ry", compression: LOSSY_DCT, pixelType: 1, index: -1, caseInsensitive: true },
        { name: "ry", compression: LOSSY_DCT, pixelType: 2, index: -1, caseInsensitive: true },
        { name: "a", compression: RLE, pixelType: 0, index: -1, caseInsensitive: true },
        { name: "a", compression: RLE, pixelType: 1, index: -1, caseInsensitive: true },
        { name: "a", compression: RLE, pixelType: 2, index: -1, caseInsensitive: true }
      ];
      function ensureAvailable(totalLength, cursor, size, context) {
        if (size < 0 || cursor.value < 0 || cursor.value + size > totalLength) {
          throw new Error(`Truncated DWA payload while reading ${context}.`);
        }
      }
      function ensureSafeInteger(value, context) {
        const max = BigInt(Number.MAX_SAFE_INTEGER);
        const min = BigInt(Number.MIN_SAFE_INTEGER);
        if (value > max || value < min) {
          throw new Error(`DWA value exceeded safe integer range while reading ${context}.`);
        }
        return Number(value);
      }
      function readUint8(view, cursor) {
        ensureAvailable(view.byteLength, cursor, 1, "uint8");
        const value = view.getUint8(cursor.value);
        cursor.value += 1;
        return value;
      }
      function readUint16(view, cursor) {
        ensureAvailable(view.byteLength, cursor, 2, "uint16");
        const value = view.getUint16(cursor.value, true);
        cursor.value += 2;
        return value;
      }
      function readUint32(view, cursor) {
        ensureAvailable(view.byteLength, cursor, 4, "uint32");
        const value = view.getUint32(cursor.value, true);
        cursor.value += 4;
        return value;
      }
      function readInt64(view, cursor) {
        ensureAvailable(view.byteLength, cursor, 8, "int64");
        let value;
        if ("getBigInt64" in DataView.prototype) {
          value = ensureSafeInteger(view.getBigInt64(cursor.value, true), "int64");
        } else {
          const low = BigInt(view.getUint32(cursor.value, true));
          const high = BigInt(view.getInt32(cursor.value + 4, true));
          value = ensureSafeInteger((high << 32n) + low, "int64");
        }
        cursor.value += 8;
        return value;
      }
      function readUint8FromArray(input, cursor) {
        if (cursor.value < 0 || cursor.value >= input.length) {
          throw new Error("Truncated DWA Huffman payload.");
        }
        const value = input[cursor.value];
        cursor.value += 1;
        return value;
      }
      function readCStringWithin(input, cursor, limit, context) {
        if (limit < cursor.value || limit > input.length) {
          throw new Error(`Invalid DWA bounded read while parsing ${context}.`);
        }
        const start = cursor.value;
        while (cursor.value < limit) {
          if (input[cursor.value] === 0) {
            const value = TEXT_DECODER.decode(input.subarray(start, cursor.value));
            cursor.value += 1;
            return value;
          }
          cursor.value += 1;
        }
        throw new Error(`Unterminated DWA string while parsing ${context}.`);
      }
      function clearHuffmanDecodingTable(table) {
        for (let i = 0; i < HUF_DECSIZE; i++) {
          table[i] = { len: 0, lit: 0, p: null };
        }
      }
      function getBits(nBits, state, input, cursor) {
        while (state.lc < nBits) {
          state.c = (state.c << 8 | readUint8FromArray(input, cursor)) >>> 0;
          state.lc += 8;
        }
        state.lc -= nBits;
        return state.c >>> state.lc & (1 << nBits) - 1;
      }
      var HUF_TABLE_BUFFER = new Int32Array(59);
      function hufLength(code) {
        return code & 63;
      }
      function hufCode(code) {
        return code >>> 6;
      }
      function hufCanonicalCodeTable(hcode) {
        HUF_TABLE_BUFFER.fill(0);
        for (let i = 0; i < HUF_ENCSIZE; i++) {
          HUF_TABLE_BUFFER[hcode[i]] += 1;
        }
        let c = 0;
        for (let i = 58; i > 0; i--) {
          const next = c + HUF_TABLE_BUFFER[i] >> 1;
          HUF_TABLE_BUFFER[i] = c;
          c = next;
        }
        for (let i = 0; i < HUF_ENCSIZE; i++) {
          const length = hcode[i];
          if (length > 0) {
            hcode[i] = length | HUF_TABLE_BUFFER[length]++ << 6;
          }
        }
      }
      function hufUnpackEncTable(input, cursor, maxTableBytes, minSymbol, maxSymbol, hcode) {
        const start = cursor.value;
        const state = { c: 0, lc: 0 };
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          if (cursor.value - start > maxTableBytes) {
            throw new Error("Invalid DWA Huffman table payload.");
          }
          const length = getBits(6, state, input, cursor);
          hcode[symbol] = length;
          if (length === LONG_ZEROCODE_RUN) {
            if (cursor.value - start > maxTableBytes) {
              throw new Error("Invalid DWA Huffman table payload.");
            }
            let zeroRun = getBits(8, state, input, cursor) + SHORTEST_LONG_RUN;
            if (symbol + zeroRun > maxSymbol + 1) {
              throw new Error("Invalid DWA Huffman zero-run.");
            }
            while (zeroRun-- > 0) {
              hcode[symbol++] = 0;
            }
            symbol--;
          } else if (length >= SHORT_ZEROCODE_RUN) {
            let zeroRun = length - SHORT_ZEROCODE_RUN + 2;
            if (symbol + zeroRun > maxSymbol + 1) {
              throw new Error("Invalid DWA Huffman zero-run.");
            }
            while (zeroRun-- > 0) {
              hcode[symbol++] = 0;
            }
            symbol--;
          }
        }
        hufCanonicalCodeTable(hcode);
      }
      function hufBuildDecTable(hcode, minSymbol, maxSymbol, table) {
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const code = hufCode(hcode[symbol]);
          const length = hufLength(hcode[symbol]);
          if (code >>> length) {
            throw new Error("Invalid DWA Huffman code.");
          }
          if (length > HUF_DECBITS) {
            const entry = table[code >>> length - HUF_DECBITS];
            if (entry.len) {
              throw new Error("Invalid DWA Huffman decode table entry.");
            }
            entry.lit += 1;
            if (entry.p) {
              entry.p.push(symbol);
            } else {
              entry.p = [symbol];
            }
          } else if (length) {
            const base = code << HUF_DECBITS - length;
            const count = 1 << HUF_DECBITS - length;
            for (let i = 0; i < count; i++) {
              const entry = table[base + i];
              if (entry.len || entry.p) {
                throw new Error("Invalid DWA Huffman decode table entry.");
              }
              entry.len = length;
              entry.lit = symbol;
            }
          }
        }
      }
      function getChar(state, input, cursor) {
        state.c = (state.c << 8 | readUint8FromArray(input, cursor)) >>> 0;
        state.lc += 8;
      }
      function getCode(symbol, runLengthCode, state, input, cursor, outBuffer, outOffset, outEnd) {
        if (symbol === runLengthCode) {
          if (state.lc < 8) {
            getChar(state, input, cursor);
          }
          state.lc -= 8;
          let repeatCount = state.c >>> state.lc & 255;
          if (outOffset.value === 0 || outOffset.value + repeatCount > outEnd) {
            throw new Error("Invalid DWA run-length code.");
          }
          const last = outBuffer[outOffset.value - 1];
          while (repeatCount-- > 0) {
            outBuffer[outOffset.value++] = last;
          }
        } else if (outOffset.value < outEnd) {
          outBuffer[outOffset.value++] = symbol;
        } else {
          throw new Error("DWA Huffman decode overflow.");
        }
      }
      function hufDecode(encodingTable, decodingTable, input, cursor, nBits, runLengthCode, outSize, outBuffer, outOffset) {
        const state = { c: 0, lc: 0 };
        const inOffsetEnd = Math.trunc(cursor.value + (nBits + 7) / 8);
        while (cursor.value < inOffsetEnd) {
          getChar(state, input, cursor);
          while (state.lc >= HUF_DECBITS) {
            const index = state.c >>> state.lc - HUF_DECBITS & HUF_DECMASK;
            const entry = decodingTable[index];
            if (entry.len) {
              state.lc -= entry.len;
              getCode(entry.lit, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
            } else {
              if (!entry.p) {
                throw new Error("DWA Huffman decode failed.");
              }
              let matched = false;
              for (let i = 0; i < entry.lit; i++) {
                const symbol = entry.p[i];
                const length = hufLength(encodingTable[symbol]);
                while (state.lc < length && cursor.value < inOffsetEnd) {
                  getChar(state, input, cursor);
                }
                if (state.lc >= length) {
                  const code = hufCode(encodingTable[symbol]);
                  const candidate = state.c >>> state.lc - length & (1 << length) - 1;
                  if (code === candidate) {
                    state.lc -= length;
                    getCode(symbol, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
                    matched = true;
                    break;
                  }
                }
              }
              if (!matched) {
                throw new Error("DWA Huffman decode failed.");
              }
            }
          }
        }
        const pad = 8 - nBits & 7;
        state.c >>>= pad;
        state.lc -= pad;
        while (state.lc > 0) {
          const entry = decodingTable[state.c << HUF_DECBITS - state.lc & HUF_DECMASK];
          if (!entry.len) {
            throw new Error("DWA Huffman decode failed.");
          }
          state.lc -= entry.len;
          getCode(entry.lit, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
        }
      }
      function hufUncompress(input, view, cursor, nCompressed, out, nRaw) {
        const outOffset = { value: 0 };
        const initialOffset = cursor.value;
        const minSymbol = readUint32(view, cursor);
        const maxSymbol = readUint32(view, cursor);
        readUint32(view, cursor);
        const nBits = readUint32(view, cursor);
        readUint32(view, cursor);
        if (minSymbol < 0 || minSymbol >= HUF_ENCSIZE || maxSymbol < 0 || maxSymbol >= HUF_ENCSIZE || minSymbol > maxSymbol) {
          throw new Error("Invalid DWA Huffman symbol bounds.");
        }
        const encodingTable = new Int32Array(HUF_ENCSIZE);
        const decodingTable = new Array(HUF_DECSIZE);
        clearHuffmanDecodingTable(decodingTable);
        const tableBytes = nCompressed - (cursor.value - initialOffset);
        if (tableBytes < 0) {
          throw new Error("Invalid DWA Huffman payload size.");
        }
        hufUnpackEncTable(input, cursor, tableBytes, minSymbol, maxSymbol, encodingTable);
        if (nBits > 8 * (nCompressed - (cursor.value - initialOffset))) {
          throw new Error("Invalid DWA Huffman bit count.");
        }
        hufBuildDecTable(encodingTable, minSymbol, maxSymbol, decodingTable);
        hufDecode(encodingTable, decodingTable, input, cursor, nBits, maxSymbol, nRaw, out, outOffset);
        if (outOffset.value !== nRaw) {
          throw new Error("DWA Huffman output size mismatch.");
        }
      }
      var DWA_DC_SCRATCH = {
        inflate: new Uint8Array(0),
        output: new Uint8Array(0)
      };
      function undoZipPredictorAndInterleave(data, output) {
        const length = data.length;
        if (length === 0) {
          return data;
        }
        const half = length + 1 >> 1;
        let predicted = data[0];
        output[0] = predicted;
        for (let i = 1; i < half; i++) {
          predicted = predicted + data[i] - 128 & 255;
          output[i << 1] = predicted;
        }
        for (let i = half; i < length; i++) {
          predicted = predicted + data[i] - 128 & 255;
          output[(i - half << 1) + 1] = predicted;
        }
        return output;
      }
      function ensureDwaScratchBuffer(buffer, size) {
        return buffer.byteLength >= size ? buffer.subarray(0, size) : new Uint8Array(size);
      }
      function uncompressZipStyle(input, offset, size, expectedUncompressedSize, scratch) {
        if (size < 0 || offset < 0 || offset + size > input.length) {
          throw new Error("Invalid DWA ZIP payload bounds.");
        }
        const compressed = input.subarray(offset, offset + size);
        const inflateOut = expectedUncompressedSize > 0 ? ensureDwaScratchBuffer(scratch.inflate, expectedUncompressedSize) : scratch.inflate;
        if (expectedUncompressedSize > 0 && inflateOut !== scratch.inflate) {
          scratch.inflate = inflateOut;
        }
        const raw = expectedUncompressedSize > 0 ? (0, import_fflate.unzlibSync)(compressed, { out: inflateOut }) : (0, import_fflate.unzlibSync)(compressed);
        const outputBuffer = ensureDwaScratchBuffer(scratch.output, raw.byteLength);
        if (outputBuffer !== scratch.output) {
          scratch.output = outputBuffer;
        }
        return undoZipPredictorAndInterleave(raw, outputBuffer);
      }
      function decodeRunLength(input, expectedSize) {
        if (expectedSize < 0) {
          throw new Error("Invalid DWA RLE expected size.");
        }
        const out = new Uint8Array(expectedSize);
        let ptr = 0;
        let outPtr = 0;
        while (ptr < input.byteLength) {
          const length = input[ptr] << 24 >> 24;
          ptr += 1;
          if (length < 0) {
            const count = -length;
            if (ptr + count > input.byteLength || outPtr + count > out.byteLength) {
              throw new Error("Invalid DWA RLE payload bounds.");
            }
            out.set(input.subarray(ptr, ptr + count), outPtr);
            ptr += count;
            outPtr += count;
          } else {
            const count = length + 1;
            if (ptr >= input.byteLength || outPtr + count > out.byteLength) {
              throw new Error("Invalid DWA RLE payload bounds.");
            }
            const value = input[ptr++];
            out.fill(value, outPtr, outPtr + count);
            outPtr += count;
          }
        }
        if (outPtr !== out.byteLength) {
          throw new Error("Invalid DWA RLE payload length.");
        }
        return out;
      }
      function unRleAC(currAc, acBuffer, halfZigBlock) {
        let dctComp = 1;
        while (dctComp < 64) {
          if (currAc.value >= acBuffer.length) {
            throw new Error("Invalid DWA AC coefficient bounds.");
          }
          const acValue = acBuffer[currAc.value++];
          if (acValue === 65280) {
            dctComp = 64;
          } else if (acValue >> 8 === 255) {
            dctComp += acValue & 255;
          } else {
            halfZigBlock[dctComp++] = acValue;
          }
        }
      }
      function unZigZag(src, dst) {
        dst[0] = float16ToFloat32(src[0]);
        dst[1] = float16ToFloat32(src[1]);
        dst[2] = float16ToFloat32(src[5]);
        dst[3] = float16ToFloat32(src[6]);
        dst[4] = float16ToFloat32(src[14]);
        dst[5] = float16ToFloat32(src[15]);
        dst[6] = float16ToFloat32(src[27]);
        dst[7] = float16ToFloat32(src[28]);
        dst[8] = float16ToFloat32(src[2]);
        dst[9] = float16ToFloat32(src[4]);
        dst[10] = float16ToFloat32(src[7]);
        dst[11] = float16ToFloat32(src[13]);
        dst[12] = float16ToFloat32(src[16]);
        dst[13] = float16ToFloat32(src[26]);
        dst[14] = float16ToFloat32(src[29]);
        dst[15] = float16ToFloat32(src[42]);
        dst[16] = float16ToFloat32(src[3]);
        dst[17] = float16ToFloat32(src[8]);
        dst[18] = float16ToFloat32(src[12]);
        dst[19] = float16ToFloat32(src[17]);
        dst[20] = float16ToFloat32(src[25]);
        dst[21] = float16ToFloat32(src[30]);
        dst[22] = float16ToFloat32(src[41]);
        dst[23] = float16ToFloat32(src[43]);
        dst[24] = float16ToFloat32(src[9]);
        dst[25] = float16ToFloat32(src[11]);
        dst[26] = float16ToFloat32(src[18]);
        dst[27] = float16ToFloat32(src[24]);
        dst[28] = float16ToFloat32(src[31]);
        dst[29] = float16ToFloat32(src[40]);
        dst[30] = float16ToFloat32(src[44]);
        dst[31] = float16ToFloat32(src[53]);
        dst[32] = float16ToFloat32(src[10]);
        dst[33] = float16ToFloat32(src[19]);
        dst[34] = float16ToFloat32(src[23]);
        dst[35] = float16ToFloat32(src[32]);
        dst[36] = float16ToFloat32(src[39]);
        dst[37] = float16ToFloat32(src[45]);
        dst[38] = float16ToFloat32(src[52]);
        dst[39] = float16ToFloat32(src[54]);
        dst[40] = float16ToFloat32(src[20]);
        dst[41] = float16ToFloat32(src[22]);
        dst[42] = float16ToFloat32(src[33]);
        dst[43] = float16ToFloat32(src[38]);
        dst[44] = float16ToFloat32(src[46]);
        dst[45] = float16ToFloat32(src[51]);
        dst[46] = float16ToFloat32(src[55]);
        dst[47] = float16ToFloat32(src[60]);
        dst[48] = float16ToFloat32(src[21]);
        dst[49] = float16ToFloat32(src[34]);
        dst[50] = float16ToFloat32(src[37]);
        dst[51] = float16ToFloat32(src[47]);
        dst[52] = float16ToFloat32(src[50]);
        dst[53] = float16ToFloat32(src[56]);
        dst[54] = float16ToFloat32(src[59]);
        dst[55] = float16ToFloat32(src[61]);
        dst[56] = float16ToFloat32(src[35]);
        dst[57] = float16ToFloat32(src[36]);
        dst[58] = float16ToFloat32(src[48]);
        dst[59] = float16ToFloat32(src[49]);
        dst[60] = float16ToFloat32(src[57]);
        dst[61] = float16ToFloat32(src[58]);
        dst[62] = float16ToFloat32(src[62]);
        dst[63] = float16ToFloat32(src[63]);
      }
      function dctInverse(data) {
        for (let row = 0; row < 8; row++) {
          const rowPtr = row * 8;
          const x0 = data[rowPtr + 0];
          const x1 = data[rowPtr + 1];
          const x2 = data[rowPtr + 2];
          const x3 = data[rowPtr + 3];
          const x4 = data[rowPtr + 4];
          const x5 = data[rowPtr + 5];
          const x6 = data[rowPtr + 6];
          const x7 = data[rowPtr + 7];
          const alpha0 = DCT_C * x2;
          const alpha1 = DCT_F * x2;
          const alpha2 = DCT_C * x6;
          const alpha3 = DCT_F * x6;
          const beta0 = DCT_B * x1 + DCT_D * x3 + DCT_E * x5 + DCT_G * x7;
          const beta1 = DCT_D * x1 - DCT_G * x3 - DCT_B * x5 - DCT_E * x7;
          const beta2 = DCT_E * x1 - DCT_B * x3 + DCT_G * x5 + DCT_D * x7;
          const beta3 = DCT_G * x1 - DCT_E * x3 + DCT_D * x5 - DCT_B * x7;
          const theta0 = DCT_A * (x0 + x4);
          const theta1 = alpha0 + alpha3;
          const theta2 = alpha1 - alpha2;
          const theta3 = DCT_A * (x0 - x4);
          const gamma0 = theta0 + theta1;
          const gamma1 = theta3 + theta2;
          const gamma2 = theta3 - theta2;
          const gamma3 = theta0 - theta1;
          data[rowPtr + 0] = gamma0 + beta0;
          data[rowPtr + 1] = gamma1 + beta1;
          data[rowPtr + 2] = gamma2 + beta2;
          data[rowPtr + 3] = gamma3 + beta3;
          data[rowPtr + 4] = gamma3 - beta3;
          data[rowPtr + 5] = gamma2 - beta2;
          data[rowPtr + 6] = gamma1 - beta1;
          data[rowPtr + 7] = gamma0 - beta0;
        }
        for (let column = 0; column < 8; column++) {
          const x0 = data[column];
          const x1 = data[8 + column];
          const x2 = data[16 + column];
          const x3 = data[24 + column];
          const x4 = data[32 + column];
          const x5 = data[40 + column];
          const x6 = data[48 + column];
          const x7 = data[56 + column];
          const alpha0 = DCT_C * x2;
          const alpha1 = DCT_F * x2;
          const alpha2 = DCT_C * x6;
          const alpha3 = DCT_F * x6;
          const beta0 = DCT_B * x1 + DCT_D * x3 + DCT_E * x5 + DCT_G * x7;
          const beta1 = DCT_D * x1 - DCT_G * x3 - DCT_B * x5 - DCT_E * x7;
          const beta2 = DCT_E * x1 - DCT_B * x3 + DCT_G * x5 + DCT_D * x7;
          const beta3 = DCT_G * x1 - DCT_E * x3 + DCT_D * x5 - DCT_B * x7;
          const theta0 = DCT_A * (x0 + x4);
          const theta1 = alpha0 + alpha3;
          const theta2 = alpha1 - alpha2;
          const theta3 = DCT_A * (x0 - x4);
          const gamma0 = theta0 + theta1;
          const gamma1 = theta3 + theta2;
          const gamma2 = theta3 - theta2;
          const gamma3 = theta0 - theta1;
          data[column] = gamma0 + beta0;
          data[8 + column] = gamma1 + beta1;
          data[16 + column] = gamma2 + beta2;
          data[24 + column] = gamma3 + beta3;
          data[32 + column] = gamma3 - beta3;
          data[40 + column] = gamma2 - beta2;
          data[48 + column] = gamma1 - beta1;
          data[56 + column] = gamma0 - beta0;
        }
      }
      function csc709Inverse(data) {
        for (let i = 0; i < 64; i++) {
          const y = data[0][i];
          const cb = data[1][i];
          const cr = data[2][i];
          data[0][i] = y + 1.5747 * cr;
          data[1][i] = y - 0.1873 * cb - 0.4682 * cr;
          data[2][i] = y + 1.8556 * cb;
        }
      }
      function float32ToFloat163(value) {
        if (Object.is(value, 0)) return 0;
        FLOAT32_TO_FLOAT16_FLOAT_VIEW[0] = value;
        const bits = FLOAT32_TO_FLOAT16_INT_VIEW[0];
        const sign = bits >>> 16 & 32768;
        const exponent = (bits >>> 23 & 255) - 127 + 15;
        const mantissa = bits & 8388607;
        if (exponent <= 0) {
          if (exponent < -10) return sign;
          const m = (mantissa | 8388608) >> 1 - exponent;
          return sign | m + 4096 >> 13;
        }
        if (exponent >= 31) {
          return sign | 31744;
        }
        return sign | exponent << 10 | mantissa + 4096 >> 13;
      }
      function toLinear(value) {
        const abs = Math.abs(value);
        if (abs <= 1) {
          const linear2 = Math.pow(abs, 2.2);
          return value < 0 ? -linear2 : linear2;
        }
        const linear = Math.pow(LOG_BASE, abs - 1);
        return value < 0 ? -linear : linear;
      }
      function convertToHalf(src, dst, idx) {
        for (let i = 0; i < 64; i++) {
          dst[idx + i] = float32ToFloat163(toLinear(src[i]));
        }
      }
      function lossyDctDecode(cscSet, rowPtrs, channelData, acBuffer, dcBuffer, outBuffer, acOffset, dcOffset) {
        const c0 = cscSet.idx[0];
        const c1 = cscSet.idx[1];
        const c2 = cscSet.idx[2];
        if (c0 === void 0 || c1 === void 0 || c2 === void 0) {
          return { acConsumed: 0, dcConsumed: 0 };
        }
        const cscIndices = [c0, c1, c2];
        const dataView = new DataView(outBuffer.buffer, outBuffer.byteOffset, outBuffer.byteLength);
        const outWords = new Uint16Array(
          outBuffer.buffer,
          outBuffer.byteOffset,
          outBuffer.byteLength >> 1
        );
        const width = channelData[c0].width;
        const height = channelData[c0].height;
        const numComp = 3;
        const numFullBlocksX = Math.floor(width / 8);
        const numBlocksX = Math.ceil(width / 8);
        const numBlocksY = Math.ceil(height / 8);
        const leftoverX = width - (numBlocksX - 1) * 8;
        const leftoverY = height - (numBlocksY - 1) * 8;
        const currAcComp = { value: acOffset };
        const currDcComp = new Array(numComp);
        const dctData = new Array(numComp);
        const halfZigBlock = new Array(numComp);
        const rowBlock = new Array(numComp);
        const rowOffsets = new Array(numComp);
        for (let comp = 0; comp < numComp; comp++) {
          rowOffsets[comp] = rowPtrs[cscIndices[comp]];
          currDcComp[comp] = comp < 1 ? dcOffset : currDcComp[comp - 1] + numBlocksX * numBlocksY;
          dctData[comp] = new Float32Array(64);
          halfZigBlock[comp] = new Uint16Array(64);
          rowBlock[comp] = new Uint16Array(numBlocksX * 64);
        }
        for (let blockY = 0; blockY < numBlocksY; blockY++) {
          let maxY = 8;
          if (blockY === numBlocksY - 1) maxY = leftoverY;
          let maxX = 8;
          for (let blockX = 0; blockX < numBlocksX; blockX++) {
            if (blockX === numBlocksX - 1) maxX = leftoverX;
            for (let comp = 0; comp < numComp; comp++) {
              halfZigBlock[comp].fill(0);
              if (currDcComp[comp] >= dcBuffer.length) {
                throw new Error("Invalid DWA DC coefficient bounds.");
              }
              halfZigBlock[comp][0] = dcBuffer[currDcComp[comp]++];
              unRleAC(currAcComp, acBuffer, halfZigBlock[comp]);
              unZigZag(halfZigBlock[comp], dctData[comp]);
              dctInverse(dctData[comp]);
            }
            csc709Inverse(dctData);
            for (let comp = 0; comp < numComp; comp++) {
              convertToHalf(dctData[comp], rowBlock[comp], blockX * 64);
            }
          }
          for (let comp = 0; comp < numComp; comp++) {
            const channelIndex = cscIndices[comp];
            const sampleWords = channelData[channelIndex].sampleWords;
            for (let y = 8 * blockY; y < 8 * blockY + maxY; y++) {
              let offsetWords = rowOffsets[comp][y] >> 1;
              for (let blockX = 0; blockX < numFullBlocksX; blockX++) {
                const src = blockX * 64 + (y & 7) * 8;
                outWords[offsetWords + 0 * sampleWords] = rowBlock[comp][src + 0];
                outWords[offsetWords + 1 * sampleWords] = rowBlock[comp][src + 1];
                outWords[offsetWords + 2 * sampleWords] = rowBlock[comp][src + 2];
                outWords[offsetWords + 3 * sampleWords] = rowBlock[comp][src + 3];
                outWords[offsetWords + 4 * sampleWords] = rowBlock[comp][src + 4];
                outWords[offsetWords + 5 * sampleWords] = rowBlock[comp][src + 5];
                outWords[offsetWords + 6 * sampleWords] = rowBlock[comp][src + 6];
                outWords[offsetWords + 7 * sampleWords] = rowBlock[comp][src + 7];
                offsetWords += 8 * sampleWords;
              }
            }
            if (numFullBlocksX !== numBlocksX) {
              for (let y = 8 * blockY; y < 8 * blockY + maxY; y++) {
                const offsetWords = (rowOffsets[comp][y] >> 1) + 8 * numFullBlocksX * sampleWords;
                const src = numFullBlocksX * 64 + (y & 7) * 8;
                for (let x = 0; x < maxX; x++) {
                  outWords[offsetWords + x * sampleWords] = rowBlock[comp][src + x];
                }
              }
            }
          }
        }
        for (let comp = 0; comp < numComp; comp++) {
          const channelIndex = cscIndices[comp];
          const channel = channelData[channelIndex];
          channel.decoded = true;
          if (channel.pixelType !== 2) {
            continue;
          }
          const sampleWords = channel.sampleWords;
          for (let y = 0; y < height; y++) {
            const offset = rowOffsets[comp][y];
            let srcWords = offset >> 1;
            for (let x = 0; x < width; x++) {
              dataView.setFloat32(
                offset + x * INT16_SIZE * sampleWords,
                float16ToFloat32(outWords[srcWords]),
                true
              );
              srcWords += sampleWords;
            }
          }
        }
        return {
          acConsumed: currAcComp.value - acOffset,
          dcConsumed: currDcComp[numComp - 1] - dcOffset
        };
      }
      function lossyDctChannelDecode(channelIndex, rowPtrs, channelData, acBuffer, dcBuffer, outBuffer, acOffset, dcOffset) {
        const dataView = new DataView(outBuffer.buffer, outBuffer.byteOffset, outBuffer.byteLength);
        const outWords = new Uint16Array(
          outBuffer.buffer,
          outBuffer.byteOffset,
          outBuffer.byteLength >> 1
        );
        const channel = channelData[channelIndex];
        const width = channel.width;
        const height = channel.height;
        const numBlocksX = Math.ceil(width / 8);
        const numBlocksY = Math.ceil(height / 8);
        const numFullBlocksX = Math.floor(width / 8);
        const leftoverX = width - (numBlocksX - 1) * 8;
        const leftoverY = height - (numBlocksY - 1) * 8;
        const currAcComp = { value: acOffset };
        let currDcComp = dcOffset;
        const dctData = new Float32Array(64);
        const halfZigBlock = new Uint16Array(64);
        const rowBlock = new Uint16Array(numBlocksX * 64);
        for (let blockY = 0; blockY < numBlocksY; blockY++) {
          let maxY = 8;
          if (blockY === numBlocksY - 1) maxY = leftoverY;
          for (let blockX = 0; blockX < numBlocksX; blockX++) {
            halfZigBlock.fill(0);
            if (currDcComp >= dcBuffer.length) {
              throw new Error("Invalid DWA DC coefficient bounds.");
            }
            halfZigBlock[0] = dcBuffer[currDcComp++];
            unRleAC(currAcComp, acBuffer, halfZigBlock);
            unZigZag(halfZigBlock, dctData);
            dctInverse(dctData);
            convertToHalf(dctData, rowBlock, blockX * 64);
          }
          for (let y = 8 * blockY; y < 8 * blockY + maxY; y++) {
            let offsetWords = rowPtrs[channelIndex][y] >> 1;
            for (let blockX = 0; blockX < numFullBlocksX; blockX++) {
              const src = blockX * 64 + (y & 7) * 8;
              for (let x = 0; x < 8; x++) {
                outWords[offsetWords + x * channel.sampleWords] = rowBlock[src + x];
              }
              offsetWords += 8 * channel.sampleWords;
            }
            if (numBlocksX !== numFullBlocksX) {
              const src = numFullBlocksX * 64 + (y & 7) * 8;
              for (let x = 0; x < leftoverX; x++) {
                outWords[offsetWords + x * channel.sampleWords] = rowBlock[src + x];
              }
            }
          }
        }
        if (channel.pixelType === 2) {
          for (let y = 0; y < height; y++) {
            const offset = rowPtrs[channelIndex][y];
            let srcWords = offset >> 1;
            for (let x = 0; x < width; x++) {
              dataView.setFloat32(
                offset + x * INT16_SIZE * channel.sampleWords,
                float16ToFloat32(outWords[srcWords]),
                true
              );
              srcWords += channel.sampleWords;
            }
          }
        }
        channel.decoded = true;
        return {
          acConsumed: currAcComp.value - acOffset,
          dcConsumed: currDcComp - dcOffset
        };
      }
      function suffixForChannel(name) {
        const index = name.lastIndexOf(".");
        return index >= 0 ? name.slice(index + 1) : name;
      }
      function matchesRule(channelName, rule) {
        if (rule.caseInsensitive) {
          return channelName.localeCompare(rule.name, void 0, { sensitivity: "accent" }) === 0;
        }
        return channelName === rule.name;
      }
      function parseDwaHeader(view, cursor) {
        return {
          version: readInt64(view, cursor),
          unknownUncompressedSize: readInt64(view, cursor),
          unknownCompressedSize: readInt64(view, cursor),
          acCompressedSize: readInt64(view, cursor),
          dcCompressedSize: readInt64(view, cursor),
          rleCompressedSize: readInt64(view, cursor),
          rleUncompressedSize: readInt64(view, cursor),
          rleRawSize: readInt64(view, cursor),
          totalAcUncompressedCount: readInt64(view, cursor),
          totalDcUncompressedCount: readInt64(view, cursor),
          acCompression: readInt64(view, cursor)
        };
      }
      function parseDwaRules(bytes, view, cursor) {
        const rulesSize = readUint16(view, cursor);
        if (rulesSize < 2) {
          throw new Error("Invalid DWA channel rules payload size.");
        }
        const rulesEnd = cursor.value + (rulesSize - 2);
        if (rulesEnd > bytes.length) {
          throw new Error("Truncated DWA channel rules payload.");
        }
        const rules = [];
        while (cursor.value < rulesEnd) {
          const name = readCStringWithin(bytes, cursor, rulesEnd, "DWA channel rule name");
          const value = readUint8(view, cursor);
          const compression = value >> 2 & 3;
          const index = (value >> 4) - 1;
          const caseInsensitive = (value & 1) !== 0;
          const pixelType = readUint8(view, cursor);
          rules.push({
            name,
            compression,
            index,
            pixelType,
            caseInsensitive
          });
        }
        if (cursor.value !== rulesEnd) {
          throw new Error("Invalid DWA channel rules alignment.");
        }
        return rules;
      }
      function decodeDwaChunk(context) {
        if (!context.part.dataWindow) {
          throw new Error("Missing DWA part data window.");
        }
        if (context.linesInChunk <= 0) {
          return new Uint8Array(0);
        }
        const xMin = context.part.dataWindow.xMin;
        const xMax = context.part.dataWindow.xMax;
        const columns = xMax - xMin + 1;
        const lines = context.linesInChunk;
        for (const channel of context.part.channels) {
          const xSampling = channel.xSampling > 0 ? channel.xSampling : 1;
          const ySampling = channel.ySampling > 0 ? channel.ySampling : 1;
          if (xSampling !== 1 || ySampling !== 1) {
            throw new Error(
              "DWAA/DWAB decoding currently requires xSampling=1 and ySampling=1 for all channels."
            );
          }
        }
        const bytes = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
        const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        const cursor = { value: 0 };
        const header = parseDwaHeader(view, cursor);
        if (header.version < 1 || header.version > 2) {
          throw new Error(`Unsupported DWA version ${header.version}.`);
        }
        const rules = header.version >= 2 ? parseDwaRules(bytes, view, cursor) : LEGACY_DWA_RULES;
        if (header.unknownCompressedSize > 0 || header.unknownUncompressedSize > 0) {
          throw new Error("DWAA/DWAB UNKNOWN channel blocks are not supported.");
        }
        const channelData = context.part.channels.map((channel) => ({
          name: channel.name,
          compression: UNKNOWN,
          decoded: false,
          pixelType: channel.pixelType,
          sampleWords: channel.pixelType === 1 ? 1 : 2,
          pLinear: channel.pLinear,
          width: columns,
          height: lines
        }));
        const cscSet = { idx: new Array(3) };
        for (let offset = 0; offset < channelData.length; offset++) {
          const channel = channelData[offset];
          const suffix = suffixForChannel(channel.name);
          for (const rule of rules) {
            if (rule.pixelType !== channel.pixelType) continue;
            if (!matchesRule(suffix, rule)) continue;
            channel.compression = rule.compression;
            if (rule.index >= 0) {
              cscSet.idx[rule.index] = offset;
            }
            break;
          }
        }
        for (const channel of channelData) {
          if (channel.compression !== LOSSY_DCT && channel.compression !== RLE) {
            throw new Error(`Unsupported DWA channel compression for channel ${channel.name}.`);
          }
          if (channel.compression === LOSSY_DCT && channel.pixelType !== 1 && channel.pixelType !== 2) {
            throw new Error(`Unsupported DWA lossy channel pixel type for channel ${channel.name}.`);
          }
        }
        let acBuffer = new Uint16Array(0);
        let dcBuffer = new Uint16Array(0);
        let rleBuffer = new Uint8Array(0);
        if (header.acCompressedSize > 0) {
          if (cursor.value + header.acCompressedSize > bytes.length) {
            throw new Error("Truncated DWA AC payload.");
          }
          switch (header.acCompression) {
            case STATIC_HUFFMAN: {
              acBuffer = new Uint16Array(header.totalAcUncompressedCount);
              const acStart = cursor.value;
              hufUncompress(
                bytes,
                view,
                cursor,
                header.acCompressedSize,
                acBuffer,
                header.totalAcUncompressedCount
              );
              cursor.value = acStart + header.acCompressedSize;
              break;
            }
            case DEFLATE: {
              const compressed = bytes.subarray(cursor.value, cursor.value + header.acCompressedSize);
              const decoded = (0, import_fflate.unzlibSync)(compressed, {
                out: new Uint8Array(header.totalAcUncompressedCount * INT16_SIZE)
              });
              if (decoded.byteLength % 2 !== 0) {
                throw new Error("Invalid DWA AC DEFLATE payload size.");
              }
              const decodedWords = decoded.byteLength / 2;
              if (decodedWords !== header.totalAcUncompressedCount) {
                throw new Error("Invalid DWA AC DEFLATE payload length.");
              }
              const decodedView = new Uint16Array(decoded.buffer, decoded.byteOffset, decodedWords);
              acBuffer = new Uint16Array(decodedWords);
              acBuffer.set(decodedView);
              cursor.value += header.acCompressedSize;
              break;
            }
            default:
              throw new Error(`Unsupported DWA AC compression mode ${header.acCompression}.`);
          }
        } else if (header.totalAcUncompressedCount !== 0) {
          throw new Error("Invalid DWA AC payload metadata.");
        }
        if (header.dcCompressedSize > 0) {
          const dcBytes = uncompressZipStyle(
            bytes,
            cursor.value,
            header.dcCompressedSize,
            header.totalDcUncompressedCount * INT16_SIZE,
            DWA_DC_SCRATCH
          );
          if (dcBytes.byteLength % 2 !== 0) {
            throw new Error("Invalid DWA DC payload size.");
          }
          const dcWords = dcBytes.byteLength / 2;
          if (dcWords !== header.totalDcUncompressedCount) {
            throw new Error("Invalid DWA DC payload length.");
          }
          const dcView = new Uint16Array(dcBytes.buffer, dcBytes.byteOffset, dcWords);
          dcBuffer = new Uint16Array(dcWords);
          dcBuffer.set(dcView);
          cursor.value += header.dcCompressedSize;
        } else if (header.totalDcUncompressedCount !== 0) {
          throw new Error("Invalid DWA DC payload metadata.");
        }
        if (header.rleRawSize > 0) {
          if (cursor.value + header.rleCompressedSize > bytes.length) {
            throw new Error("Truncated DWA RLE payload.");
          }
          const compressed = bytes.subarray(cursor.value, cursor.value + header.rleCompressedSize);
          const decoded = (0, import_fflate.unzlibSync)(compressed, {
            out: new Uint8Array(header.rleUncompressedSize)
          });
          if (decoded.byteLength !== header.rleUncompressedSize) {
            throw new Error("Invalid DWA RLE intermediate payload length.");
          }
          const decodedRle = decodeRunLength(decoded, header.rleRawSize);
          rleBuffer = new Uint8Array(decodedRle.byteLength);
          rleBuffer.set(decodedRle);
          cursor.value += header.rleCompressedSize;
        } else if (header.rleCompressedSize !== 0 || header.rleUncompressedSize !== 0) {
          throw new Error("Invalid DWA RLE payload metadata.");
        }
        let outputSize = 0;
        const rowOffsets = new Array(channelData.length);
        for (let i = 0; i < channelData.length; i++) {
          rowOffsets[i] = new Int32Array(lines);
        }
        for (let y = 0; y < lines; y++) {
          for (let chan = 0; chan < channelData.length; chan++) {
            rowOffsets[chan][y] = outputSize;
            outputSize += channelData[chan].width * channelData[chan].sampleWords * INT16_SIZE;
          }
        }
        const outBuffer = new Uint8Array(outputSize);
        let acOffset = 0;
        let dcOffset = 0;
        if (cscSet.idx[0] !== void 0 && cscSet.idx[1] !== void 0 && cscSet.idx[2] !== void 0) {
          const usage = lossyDctDecode(
            cscSet,
            rowOffsets,
            channelData,
            acBuffer,
            dcBuffer,
            outBuffer,
            acOffset,
            dcOffset
          );
          acOffset += usage.acConsumed;
          dcOffset += usage.dcConsumed;
        }
        let rleOffset = 0;
        for (let i = 0; i < channelData.length; i++) {
          const channel = channelData[i];
          if (channel.decoded) continue;
          switch (channel.compression) {
            case RLE: {
              for (let y = 0; y < lines; y++) {
                let rowOffsetBytes = rowOffsets[i][y];
                for (let x = 0; x < channel.width; x++) {
                  for (let byte = 0; byte < channel.sampleWords * INT16_SIZE; byte++) {
                    const src = rleOffset + byte * channel.width * channel.height;
                    if (src < 0 || src >= rleBuffer.length) {
                      throw new Error("Invalid DWA RLE planar bounds.");
                    }
                    outBuffer[rowOffsetBytes++] = rleBuffer[src];
                  }
                  rleOffset++;
                }
              }
              channel.decoded = true;
              break;
            }
            case LOSSY_DCT: {
              const usage = lossyDctChannelDecode(
                i,
                rowOffsets,
                channelData,
                acBuffer,
                dcBuffer,
                outBuffer,
                acOffset,
                dcOffset
              );
              acOffset += usage.acConsumed;
              dcOffset += usage.dcConsumed;
              break;
            }
            default:
              throw new Error(`Unsupported DWA channel compression for channel ${channel.name}.`);
          }
        }
        return outBuffer;
      }
      function decodeDwaBlock(context) {
        try {
          return decodeDwaChunk(context);
        } catch (error) {
          if (error instanceof ExrError) {
            throw error;
          }
          const reason = error instanceof Error ? error.message : String(error);
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress DWAA/DWAB chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize,
            reason
          });
        }
      }
      var USHORT_RANGE = 1 << 16;
      var BITMAP_SIZE = USHORT_RANGE >> 3;
      var HUF_ENCBITS2 = 16;
      var HUF_DECBITS2 = 14;
      var HUF_ENCSIZE2 = (1 << HUF_ENCBITS2) + 1;
      var HUF_DECSIZE2 = 1 << HUF_DECBITS2;
      var HUF_DECMASK2 = HUF_DECSIZE2 - 1;
      var SHORT_ZEROCODE_RUN2 = 59;
      var LONG_ZEROCODE_RUN2 = 63;
      var SHORTEST_LONG_RUN2 = 2 + LONG_ZEROCODE_RUN2 - SHORT_ZEROCODE_RUN2;
      var NBITS = 16;
      var A_OFFSET = 1 << NBITS - 1;
      var MOD_MASK = (1 << NBITS) - 1;
      function modulo2(value, base) {
        const result = value % base;
        return result < 0 ? result + base : result;
      }
      function firstSampleCoordinate2(min, sampling) {
        if (sampling <= 1) return min;
        const remainder = modulo2(min, sampling);
        return remainder === 0 ? min : min + (sampling - remainder);
      }
      function countSamplesInRange2(min, max, sampling) {
        if (sampling <= 0 || max < min) return 0;
        const first = firstSampleCoordinate2(min, sampling);
        if (first > max) return 0;
        return Math.floor((max - first) / sampling) + 1;
      }
      function isSampledCoordinate2(value, firstSample, sampling) {
        if (sampling <= 1) return true;
        if (value < firstSample) return false;
        return (value - firstSample) % sampling === 0;
      }
      function countSampledRowsInRange(start, end, sampleOrigin, sampling) {
        if (end < start) return 0;
        if (sampling <= 1) return end - start + 1;
        let count = 0;
        for (let y = start; y <= end; y++) {
          if (isSampledCoordinate2(y, sampleOrigin, sampling)) {
            count++;
          }
        }
        return count;
      }
      function readUint162(view, cursor) {
        if (cursor.value + 2 > view.byteLength) {
          throw new Error("Truncated PIZ payload.");
        }
        const value = view.getUint16(cursor.value, true);
        cursor.value += 2;
        return value;
      }
      function readUint322(view, cursor) {
        if (cursor.value + 4 > view.byteLength) {
          throw new Error("Truncated PIZ payload.");
        }
        const value = view.getUint32(cursor.value, true);
        cursor.value += 4;
        return value;
      }
      function reverseLutFromBitmap(bitmap, lut) {
        let k = 0;
        for (let i = 0; i < USHORT_RANGE; i++) {
          if (i === 0 || bitmap[i >> 3] & 1 << (i & 7)) {
            lut[k++] = i;
          }
        }
        const n = k - 1;
        while (k < USHORT_RANGE) {
          lut[k++] = 0;
        }
        return n;
      }
      function clearHuffmanDecodingTable2(table) {
        for (let i = 0; i < HUF_DECSIZE2; i++) {
          table[i] = { len: 0, lit: 0, p: null };
        }
      }
      function getBits2(nBits, state, input, cursor) {
        while (state.lc < nBits) {
          state.c = (state.c << 8 | readUint8FromArray2(input, cursor)) >>> 0;
          state.lc += 8;
        }
        state.lc -= nBits;
        return state.c >>> state.lc & (1 << nBits) - 1;
      }
      var HUF_TABLE_BUFFER2 = new Int32Array(59);
      function hufCanonicalCodeTable2(hcode) {
        HUF_TABLE_BUFFER2.fill(0);
        for (let i = 0; i < HUF_ENCSIZE2; i++) {
          HUF_TABLE_BUFFER2[hcode[i]] += 1;
        }
        let c = 0;
        for (let i = 58; i > 0; i--) {
          const nextCode = c + HUF_TABLE_BUFFER2[i] >> 1;
          HUF_TABLE_BUFFER2[i] = c;
          c = nextCode;
        }
        for (let i = 0; i < HUF_ENCSIZE2; i++) {
          const length = hcode[i];
          if (length > 0) {
            hcode[i] = length | HUF_TABLE_BUFFER2[length]++ << 6;
          }
        }
      }
      function hufUnpackEncTable2(input, cursor, maxTableBytes, minSymbol, maxSymbol, hcode) {
        const start = cursor.value;
        const state = { c: 0, lc: 0 };
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          if (cursor.value - start > maxTableBytes) {
            throw new Error("Invalid PIZ Huffman table payload.");
          }
          const length = getBits2(6, state, input, cursor);
          hcode[symbol] = length;
          if (length === LONG_ZEROCODE_RUN2) {
            if (cursor.value - start > maxTableBytes) {
              throw new Error("Invalid PIZ Huffman table payload.");
            }
            let zeroRun = getBits2(8, state, input, cursor) + SHORTEST_LONG_RUN2;
            if (symbol + zeroRun > maxSymbol + 1) {
              throw new Error("Invalid PIZ Huffman zero-run.");
            }
            while (zeroRun-- > 0) {
              hcode[symbol++] = 0;
            }
            symbol--;
          } else if (length >= SHORT_ZEROCODE_RUN2) {
            let zeroRun = length - SHORT_ZEROCODE_RUN2 + 2;
            if (symbol + zeroRun > maxSymbol + 1) {
              throw new Error("Invalid PIZ Huffman zero-run.");
            }
            while (zeroRun-- > 0) {
              hcode[symbol++] = 0;
            }
            symbol--;
          }
        }
        hufCanonicalCodeTable2(hcode);
      }
      function hufLength2(code) {
        return code & 63;
      }
      function hufCode2(code) {
        return code >>> 6;
      }
      function hufBuildDecTable2(hcode, minSymbol, maxSymbol, table) {
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const code = hufCode2(hcode[symbol]);
          const length = hufLength2(hcode[symbol]);
          if (code >>> length) {
            throw new Error("Invalid PIZ Huffman code.");
          }
          if (length > HUF_DECBITS2) {
            const entry = table[code >>> length - HUF_DECBITS2];
            if (entry.len) {
              throw new Error("Invalid PIZ Huffman decode table entry.");
            }
            entry.lit += 1;
            if (entry.p) {
              entry.p.push(symbol);
            } else {
              entry.p = [symbol];
            }
          } else if (length) {
            const base = code << HUF_DECBITS2 - length;
            const count = 1 << HUF_DECBITS2 - length;
            for (let i = 0; i < count; i++) {
              const entry = table[base + i];
              if (entry.len || entry.p) {
                throw new Error("Invalid PIZ Huffman decode table entry.");
              }
              entry.len = length;
              entry.lit = symbol;
            }
          }
        }
      }
      function readUint8FromArray2(input, cursor) {
        if (cursor.value >= input.length) {
          throw new Error("Truncated PIZ Huffman payload.");
        }
        const value = input[cursor.value];
        cursor.value += 1;
        return value;
      }
      function getChar2(state, input, cursor) {
        state.c = (state.c << 8 | readUint8FromArray2(input, cursor)) >>> 0;
        state.lc += 8;
      }
      function getCode2(symbol, runLengthCode, state, input, cursor, outBuffer, outOffset, outEnd) {
        if (symbol === runLengthCode) {
          if (state.lc < 8) {
            getChar2(state, input, cursor);
          }
          state.lc -= 8;
          let repeatCount = state.c >>> state.lc & 255;
          if (outOffset.value === 0 || outOffset.value + repeatCount > outEnd) {
            throw new Error("Invalid PIZ run-length code.");
          }
          const last = outBuffer[outOffset.value - 1];
          while (repeatCount-- > 0) {
            outBuffer[outOffset.value++] = last;
          }
        } else if (outOffset.value < outEnd) {
          outBuffer[outOffset.value++] = symbol;
        } else {
          throw new Error("PIZ Huffman decode overflow.");
        }
      }
      function hufDecode2(encodingTable, decodingTable, input, cursor, nBits, runLengthCode, outSize, outBuffer, outOffset) {
        const state = { c: 0, lc: 0 };
        const inOffsetEnd = Math.trunc(cursor.value + (nBits + 7) / 8);
        while (cursor.value < inOffsetEnd) {
          getChar2(state, input, cursor);
          while (state.lc >= HUF_DECBITS2) {
            const index = state.c >>> state.lc - HUF_DECBITS2 & HUF_DECMASK2;
            const entry = decodingTable[index];
            if (entry.len) {
              state.lc -= entry.len;
              getCode2(entry.lit, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
            } else {
              if (!entry.p) {
                throw new Error("PIZ Huffman decode failed.");
              }
              let matched = false;
              for (let i = 0; i < entry.lit; i++) {
                const symbol = entry.p[i];
                const length = hufLength2(encodingTable[symbol]);
                while (state.lc < length && cursor.value < inOffsetEnd) {
                  getChar2(state, input, cursor);
                }
                if (state.lc >= length) {
                  const code = hufCode2(encodingTable[symbol]);
                  const candidate = state.c >>> state.lc - length & (1 << length) - 1;
                  if (code === candidate) {
                    state.lc -= length;
                    getCode2(symbol, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
                    matched = true;
                    break;
                  }
                }
              }
              if (!matched) {
                throw new Error("PIZ Huffman decode failed.");
              }
            }
          }
        }
        const pad = 8 - nBits & 7;
        state.c >>>= pad;
        state.lc -= pad;
        while (state.lc > 0) {
          const entry = decodingTable[state.c << HUF_DECBITS2 - state.lc & HUF_DECMASK2];
          if (!entry.len) {
            throw new Error("PIZ Huffman decode failed.");
          }
          state.lc -= entry.len;
          getCode2(entry.lit, runLengthCode, state, input, cursor, outBuffer, outOffset, outSize);
        }
      }
      function hufUncompress2(input, view, cursor, nCompressed, out, nRaw) {
        const outOffset = { value: 0 };
        const initialOffset = cursor.value;
        const minSymbol = readUint322(view, cursor);
        const maxSymbol = readUint322(view, cursor);
        readUint322(view, cursor);
        const nBits = readUint322(view, cursor);
        readUint322(view, cursor);
        if (minSymbol < 0 || minSymbol >= HUF_ENCSIZE2 || maxSymbol < 0 || maxSymbol >= HUF_ENCSIZE2 || minSymbol > maxSymbol) {
          throw new Error("Invalid PIZ Huffman symbol bounds.");
        }
        const encodingTable = new Int32Array(HUF_ENCSIZE2);
        const decodingTable = new Array(HUF_DECSIZE2);
        clearHuffmanDecodingTable2(decodingTable);
        const tableBytes = nCompressed - (cursor.value - initialOffset);
        if (tableBytes < 0) {
          throw new Error("Invalid PIZ Huffman payload size.");
        }
        hufUnpackEncTable2(input, cursor, tableBytes, minSymbol, maxSymbol, encodingTable);
        if (nBits > 8 * (nCompressed - (cursor.value - initialOffset))) {
          throw new Error("Invalid PIZ Huffman bit count.");
        }
        hufBuildDecTable2(encodingTable, minSymbol, maxSymbol, decodingTable);
        hufDecode2(encodingTable, decodingTable, input, cursor, nBits, maxSymbol, nRaw, out, outOffset);
        if (outOffset.value !== nRaw) {
          throw new Error("PIZ Huffman output size mismatch.");
        }
      }
      function uint16(value) {
        return value & 65535;
      }
      function int16(value) {
        const clamped = uint16(value);
        return clamped > 32767 ? clamped - 65536 : clamped;
      }
      var waveletPair = { a: 0, b: 0 };
      function wdec14(low, high) {
        const ls = int16(low);
        const hs = int16(high);
        const ai = ls + (hs & 1) + (hs >> 1);
        const bi = ai - hs;
        waveletPair.a = ai;
        waveletPair.b = bi;
      }
      function wdec16(low, high) {
        const m = uint16(low);
        const d = uint16(high);
        const b = m - (d >> 1) & MOD_MASK;
        const a = d + b - A_OFFSET & MOD_MASK;
        waveletPair.a = a;
        waveletPair.b = b;
      }
      function wav2Decode(buffer, channelOffset, nx, ox, ny, oy, maxValue) {
        if (nx <= 0 || ny <= 0) {
          return;
        }
        const wavelet14 = maxValue < 1 << 14;
        const minDim = nx > ny ? ny : nx;
        let p = 1;
        while (p <= minDim) {
          p <<= 1;
        }
        let p2 = p >> 1;
        p >>= 2;
        while (p >= 1) {
          let py = 0;
          const ey = oy * (ny - p2);
          const oy1 = oy * p;
          const oy2 = oy * p2;
          const ox1 = ox * p;
          const ox2 = ox * p2;
          for (; py <= ey; py += oy2) {
            let px = py;
            const ex = py + ox * (nx - p2);
            for (; px <= ex; px += ox2) {
              const p01 = px + ox1;
              const p10 = px + oy1;
              const p11 = p10 + ox1;
              if (wavelet14) {
                wdec14(buffer[px + channelOffset], buffer[p10 + channelOffset]);
                const i00 = waveletPair.a;
                const i10 = waveletPair.b;
                wdec14(buffer[p01 + channelOffset], buffer[p11 + channelOffset]);
                const i01 = waveletPair.a;
                const i11 = waveletPair.b;
                wdec14(i00, i01);
                buffer[px + channelOffset] = waveletPair.a;
                buffer[p01 + channelOffset] = waveletPair.b;
                wdec14(i10, i11);
                buffer[p10 + channelOffset] = waveletPair.a;
                buffer[p11 + channelOffset] = waveletPair.b;
              } else {
                wdec16(buffer[px + channelOffset], buffer[p10 + channelOffset]);
                const i00 = waveletPair.a;
                const i10 = waveletPair.b;
                wdec16(buffer[p01 + channelOffset], buffer[p11 + channelOffset]);
                const i01 = waveletPair.a;
                const i11 = waveletPair.b;
                wdec16(i00, i01);
                buffer[px + channelOffset] = waveletPair.a;
                buffer[p01 + channelOffset] = waveletPair.b;
                wdec16(i10, i11);
                buffer[p10 + channelOffset] = waveletPair.a;
                buffer[p11 + channelOffset] = waveletPair.b;
              }
            }
            if (nx & p) {
              const p10 = px + oy1;
              if (wavelet14) {
                wdec14(buffer[px + channelOffset], buffer[p10 + channelOffset]);
              } else {
                wdec16(buffer[px + channelOffset], buffer[p10 + channelOffset]);
              }
              buffer[px + channelOffset] = waveletPair.a;
              buffer[p10 + channelOffset] = waveletPair.b;
            }
          }
          if (ny & p) {
            let px = py;
            const ex = py + ox * (nx - p2);
            for (; px <= ex; px += ox2) {
              const p01 = px + ox1;
              if (wavelet14) {
                wdec14(buffer[px + channelOffset], buffer[p01 + channelOffset]);
              } else {
                wdec16(buffer[px + channelOffset], buffer[p01 + channelOffset]);
              }
              buffer[px + channelOffset] = waveletPair.a;
              buffer[p01 + channelOffset] = waveletPair.b;
            }
          }
          p2 = p;
          p >>= 1;
        }
      }
      function applyLut(lut, data, count) {
        for (let i = 0; i < count; i++) {
          data[i] = lut[data[i]];
        }
      }
      function buildChannelLayout(part, chunkY, linesInChunk) {
        if (!part.dataWindow) {
          return { channels: [], totalWords: 0 };
        }
        const { xMin, xMax, yMin, yMax } = part.dataWindow;
        const chunkStart = Math.max(chunkY, yMin);
        const chunkEnd = Math.min(chunkY + linesInChunk - 1, yMax);
        const channels = [];
        let totalWords = 0;
        for (const channel of part.channels) {
          const xSampling = channel.xSampling > 0 ? channel.xSampling : 1;
          const ySampling = channel.ySampling > 0 ? channel.ySampling : 1;
          const sampleOriginY = firstSampleCoordinate2(yMin, ySampling);
          const sampledWidth = countSamplesInRange2(xMin, xMax, xSampling);
          const sampledRows = countSampledRowsInRange(chunkStart, chunkEnd, sampleOriginY, ySampling);
          const wordsPerSample = channel.pixelType === 1 ? 1 : 2;
          const wordsPerRow = sampledWidth * wordsPerSample;
          const wordCount = wordsPerRow * sampledRows;
          channels.push({
            sampledWidth,
            sampledRows,
            ySampling,
            sampleOriginY,
            wordsPerSample,
            wordsPerRow,
            wordStart: totalWords,
            wordEnd: totalWords + wordCount,
            wordCursor: totalWords
          });
          totalWords += wordCount;
        }
        return { channels, totalWords };
      }
      function decodePizChunk(context) {
        if (!context.part.dataWindow) {
          throw new Error("Part is missing dataWindow.");
        }
        const { channels, totalWords } = buildChannelLayout(
          context.part,
          context.chunkY,
          context.linesInChunk
        );
        const { yMin, yMax } = context.part.dataWindow;
        const compressedView = new DataView(context.buffer, context.dataPtr, context.dataSize);
        const compressedBytes = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
        const cursor = { value: 0 };
        const bitmap = new Uint8Array(BITMAP_SIZE);
        const minNonZero = readUint162(compressedView, cursor);
        const maxNonZero = readUint162(compressedView, cursor);
        if (maxNonZero >= BITMAP_SIZE) {
          throw new Error("Invalid PIZ bitmap range.");
        }
        if (minNonZero <= maxNonZero) {
          const bitmapLength = maxNonZero - minNonZero + 1;
          if (cursor.value + bitmapLength > compressedView.byteLength) {
            throw new Error("Truncated PIZ bitmap payload.");
          }
          bitmap.set(compressedBytes.subarray(cursor.value, cursor.value + bitmapLength), minNonZero);
          cursor.value += bitmapLength;
        }
        const lut = new Uint16Array(USHORT_RANGE);
        const maxValue = reverseLutFromBitmap(bitmap, lut);
        const huffmanLength = readUint322(compressedView, cursor);
        if (huffmanLength > compressedView.byteLength - cursor.value) {
          throw new Error("Invalid PIZ Huffman payload length.");
        }
        const outBuffer = new Uint16Array(totalWords);
        hufUncompress2(compressedBytes, compressedView, cursor, huffmanLength, outBuffer, totalWords);
        for (const channel of channels) {
          for (let component = 0; component < channel.wordsPerSample; component++) {
            wav2Decode(
              outBuffer,
              channel.wordStart + component,
              channel.sampledWidth,
              channel.wordsPerSample,
              channel.sampledRows,
              channel.sampledWidth * channel.wordsPerSample,
              maxValue
            );
          }
        }
        applyLut(lut, outBuffer, totalWords);
        const output = new Uint8Array(totalWords * 2);
        let outputOffset = 0;
        for (let dy = 0; dy < context.linesInChunk; dy++) {
          const y = context.chunkY + dy;
          if (y > yMax) {
            break;
          }
          if (y < yMin) {
            continue;
          }
          for (const channel of channels) {
            if (channel.wordsPerRow === 0 || channel.sampledRows === 0) {
              continue;
            }
            if (!isSampledCoordinate2(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            if (channel.wordCursor + channel.wordsPerRow > channel.wordEnd) {
              throw new Error("Invalid PIZ channel plane bounds.");
            }
            for (let i = 0; i < channel.wordsPerRow; i++) {
              const value = outBuffer[channel.wordCursor + i];
              output[outputOffset++] = value & 255;
              output[outputOffset++] = value >>> 8 & 255;
            }
            channel.wordCursor += channel.wordsPerRow;
          }
        }
        if (outputOffset !== output.byteLength) {
          throw new Error("Invalid PIZ output layout.");
        }
        return output;
      }
      function decodePizBlock(context) {
        try {
          return decodePizChunk(context);
        } catch (error) {
          if (error instanceof ExrError) {
            throw error;
          }
          const reason = error instanceof Error ? error.message : String(error);
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress PIZ chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize,
            reason
          });
        }
      }
      var import_fflate2 = require_browser();
      function modulo3(value, base) {
        const result = value % base;
        return result < 0 ? result + base : result;
      }
      function firstSampleCoordinate3(min, sampling) {
        if (sampling <= 1) return min;
        const remainder = modulo3(min, sampling);
        return remainder === 0 ? min : min + (sampling - remainder);
      }
      function countSamplesInRange3(min, max, sampling) {
        if (sampling <= 0 || max < min) return 0;
        const first = firstSampleCoordinate3(min, sampling);
        if (first > max) return 0;
        return Math.floor((max - first) / sampling) + 1;
      }
      function isSampledCoordinate3(value, firstSample, sampling) {
        if (sampling <= 1) return true;
        if (value < firstSample) return false;
        return (value - firstSample) % sampling === 0;
      }
      function buildRowPlan(context) {
        const dataWindow = context.part.dataWindow;
        if (!dataWindow) {
          throw new Error("PXR24 decode requires part dataWindow.");
        }
        const channelLayouts = context.part.channels.map((channel) => {
          const xSampling = channel.xSampling > 0 ? channel.xSampling : 1;
          const ySampling = channel.ySampling > 0 ? channel.ySampling : 1;
          const sampleOriginY = firstSampleCoordinate3(dataWindow.yMin, ySampling);
          const sampledWidth = countSamplesInRange3(dataWindow.xMin, dataWindow.xMax, xSampling);
          const bytesPerSample = channel.pixelType === 1 ? 2 : 4;
          return {
            pixelType: channel.pixelType,
            sampledWidth,
            sampleOriginY,
            ySampling,
            bytesPerSample
          };
        });
        const rows = [];
        let encodedSize = 0;
        let decodedSize = 0;
        for (let dy = 0; dy < context.linesInChunk; dy++) {
          const y = context.chunkY + dy;
          if (y < dataWindow.yMin || y > dataWindow.yMax) {
            continue;
          }
          for (const layout of channelLayouts) {
            if (layout.sampledWidth === 0) {
              continue;
            }
            if (!isSampledCoordinate3(y, layout.sampleOriginY, layout.ySampling)) {
              continue;
            }
            rows.push({
              pixelType: layout.pixelType,
              sampledWidth: layout.sampledWidth,
              bytesPerSample: layout.bytesPerSample
            });
            const encodedBytesPerSample = layout.pixelType === 2 ? 3 : layout.bytesPerSample;
            encodedSize += layout.sampledWidth * encodedBytesPerSample;
            decodedSize += layout.sampledWidth * layout.bytesPerSample;
          }
        }
        return { rows, encodedSize, decodedSize };
      }
      function decodePxr24Block(context) {
        try {
          const compressed = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
          const unpacked = (0, import_fflate2.unzlibSync)(compressed);
          const plan = buildRowPlan(context);
          if (unpacked.byteLength !== plan.encodedSize) {
            throw new Error("Invalid PXR24 intermediate payload length.");
          }
          if (plan.decodedSize !== context.expectedUncompressedSize) {
            throw new Error("Invalid PXR24 expected output length.");
          }
          const out = new Uint8Array(plan.decodedSize);
          let unpackedPtr = 0;
          let outPtr = 0;
          for (const row of plan.rows) {
            const width = row.sampledWidth;
            if (row.pixelType === 1) {
              const needed = width * 2;
              if (unpackedPtr + needed > unpacked.length) {
                throw new Error("Truncated PXR24 HALF payload.");
              }
              let p0 = unpackedPtr;
              let p1 = p0 + width;
              unpackedPtr += needed;
              let pixel = 0;
              for (let x = 0; x < width; x++) {
                const diff = (unpacked[p0++] << 8 | unpacked[p1++]) >>> 0;
                pixel = pixel + diff >>> 0;
                out[outPtr++] = pixel & 255;
                out[outPtr++] = pixel >>> 8 & 255;
              }
              continue;
            }
            if (row.pixelType === 0) {
              const needed = width * 4;
              if (unpackedPtr + needed > unpacked.length) {
                throw new Error("Truncated PXR24 UINT payload.");
              }
              let p0 = unpackedPtr;
              let p1 = p0 + width;
              let p2 = p1 + width;
              let p3 = p2 + width;
              unpackedPtr += needed;
              let pixel = 0;
              for (let x = 0; x < width; x++) {
                const diff = (unpacked[p0++] << 24 >>> 0 | unpacked[p1++] << 16 >>> 0 | unpacked[p2++] << 8 >>> 0 | unpacked[p3++] >>> 0) >>> 0;
                pixel = pixel + diff >>> 0;
                out[outPtr++] = pixel & 255;
                out[outPtr++] = pixel >>> 8 & 255;
                out[outPtr++] = pixel >>> 16 & 255;
                out[outPtr++] = pixel >>> 24 & 255;
              }
              continue;
            }
            if (row.pixelType === 2) {
              const needed = width * 3;
              if (unpackedPtr + needed > unpacked.length) {
                throw new Error("Truncated PXR24 FLOAT payload.");
              }
              let p0 = unpackedPtr;
              let p1 = p0 + width;
              let p2 = p1 + width;
              unpackedPtr += needed;
              let pixel = 0;
              for (let x = 0; x < width; x++) {
                const diff = (unpacked[p0++] << 24 >>> 0 | unpacked[p1++] << 16 >>> 0 | unpacked[p2++] << 8 >>> 0) >>> 0;
                pixel = pixel + diff >>> 0;
                out[outPtr++] = pixel & 255;
                out[outPtr++] = pixel >>> 8 & 255;
                out[outPtr++] = pixel >>> 16 & 255;
                out[outPtr++] = pixel >>> 24 & 255;
              }
              continue;
            }
            throw new Error(`Unsupported PXR24 pixel type ${row.pixelType}.`);
          }
          if (unpackedPtr !== unpacked.length || outPtr !== out.length) {
            throw new Error("PXR24 payload decode bounds mismatch.");
          }
          return out;
        } catch {
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress PXR24 chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize,
            expected: context.expectedUncompressedSize
          });
        }
      }
      function undoPredictor(data) {
        for (let i = 1; i < data.length; i++) {
          data[i] = data[i - 1] + data[i] - 128 & 255;
        }
      }
      function undoInterleave(data) {
        const length = data.length;
        const output = new Uint8Array(length);
        const half = Math.floor((length + 1) / 2);
        const first = data.subarray(0, half);
        const second = data.subarray(half);
        for (let i = 0; i < half; i++) {
          output[i * 2] = first[i];
          if (i * 2 + 1 < length) {
            output[i * 2 + 1] = second[i];
          }
        }
        return output;
      }
      function decodeRunLength2(input, expectedSize) {
        if (expectedSize < 0) {
          throw new Error("Invalid expected RLE output size.");
        }
        const output = new Uint8Array(expectedSize);
        let sourcePtr = 0;
        let outputPtr = 0;
        while (sourcePtr < input.length) {
          const length = input[sourcePtr] << 24 >> 24;
          sourcePtr += 1;
          if (length < 0) {
            const count2 = -length;
            if (sourcePtr + count2 > input.length) {
              throw new Error("Truncated RLE literal run.");
            }
            if (outputPtr + count2 > output.length) {
              throw new Error("RLE literal run exceeded expected output size.");
            }
            output.set(input.subarray(sourcePtr, sourcePtr + count2), outputPtr);
            sourcePtr += count2;
            outputPtr += count2;
            continue;
          }
          const count = length + 1;
          if (sourcePtr >= input.length) {
            throw new Error("Truncated RLE repeat run.");
          }
          if (outputPtr + count > output.length) {
            throw new Error("RLE repeat run exceeded expected output size.");
          }
          output.fill(input[sourcePtr], outputPtr, outputPtr + count);
          sourcePtr += 1;
          outputPtr += count;
        }
        if (outputPtr !== output.length) {
          throw new Error("RLE output size mismatch.");
        }
        return output;
      }
      function decodeRleBlock(context) {
        try {
          const compressed = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
          const unpacked = decodeRunLength2(compressed, context.expectedUncompressedSize);
          undoPredictor(unpacked);
          return undoInterleave(unpacked);
        } catch {
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress RLE chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize,
            expected: context.expectedUncompressedSize
          });
        }
      }
      function getScanlineLinesPerBlock(compression) {
        switch (compression) {
          case 0:
          case 1:
          case 2:
            return 1;
          case 3:
          case 5:
            return 16;
          case 4:
          case 6:
          case 7:
          case 8:
            return 32;
          case 9:
            return 256;
          default:
            return 1;
        }
      }
      var import_fflate3 = require_browser();
      function undoZipPredictorAndInterleave2(data, output) {
        const length = data.length;
        if (length === 0) return data;
        const half = length + 1 >> 1;
        let predicted = data[0];
        output[0] = predicted;
        for (let i = 1; i < half; i++) {
          predicted = predicted + data[i] - 128 & 255;
          output[i << 1] = predicted;
        }
        for (let i = half; i < length; i++) {
          predicted = predicted + data[i] - 128 & 255;
          output[(i - half << 1) + 1] = predicted;
        }
        return output;
      }
      function decodeZipStyleBlock(context) {
        try {
          const compressed = new Uint8Array(context.buffer, context.dataPtr, context.dataSize);
          let raw;
          if (context.expectedUncompressedSize > 0 && context.zipScratch) {
            if (context.zipScratch.inflate.byteLength < context.expectedUncompressedSize) {
              context.zipScratch.inflate = new Uint8Array(context.expectedUncompressedSize);
            }
            const inflateOut = context.zipScratch.inflate.subarray(0, context.expectedUncompressedSize);
            raw = (0, import_fflate3.unzlibSync)(compressed, { out: inflateOut });
          } else if (context.expectedUncompressedSize > 0) {
            raw = (0, import_fflate3.unzlibSync)(compressed, { out: new Uint8Array(context.expectedUncompressedSize) });
          } else {
            raw = (0, import_fflate3.unzlibSync)(compressed);
          }
          if (context.zipScratch) {
            if (context.zipScratch.output.byteLength < raw.byteLength) {
              context.zipScratch.output = new Uint8Array(raw.byteLength);
            }
            const output = context.zipScratch.output.subarray(0, raw.byteLength);
            return undoZipPredictorAndInterleave2(raw, output);
          }
          return undoZipPredictorAndInterleave2(raw, new Uint8Array(raw.byteLength));
        } catch {
          throw new ExrError("DECOMPRESSION_FAILED", "Failed to decompress ZIP/ZIPS chunk.", {
            partId: context.partId,
            chunkIndex: context.chunkIndex,
            size: context.dataSize
          });
        }
      }
      var READ_COMPRESSION_HANDLERS = /* @__PURE__ */ new Map([
        [
          0,
          {
            compressionId: 0,
            name: COMPRESSION_NAMES[0],
            linesPerBlock: getScanlineLinesPerBlock(0),
            decodeBlock: ({ buffer, dataPtr, dataSize }) => new Uint8Array(buffer, dataPtr, dataSize)
          }
        ],
        [
          1,
          {
            compressionId: 1,
            name: COMPRESSION_NAMES[1],
            linesPerBlock: getScanlineLinesPerBlock(1),
            decodeBlock: decodeRleBlock
          }
        ],
        [
          2,
          {
            compressionId: 2,
            name: COMPRESSION_NAMES[2],
            linesPerBlock: getScanlineLinesPerBlock(2),
            decodeBlock: decodeZipStyleBlock
          }
        ],
        [
          3,
          {
            compressionId: 3,
            name: COMPRESSION_NAMES[3],
            linesPerBlock: getScanlineLinesPerBlock(3),
            decodeBlock: decodeZipStyleBlock
          }
        ],
        [
          4,
          {
            compressionId: 4,
            name: COMPRESSION_NAMES[4],
            linesPerBlock: getScanlineLinesPerBlock(4),
            decodeBlock: decodePizBlock
          }
        ],
        [
          5,
          {
            compressionId: 5,
            name: COMPRESSION_NAMES[5],
            linesPerBlock: getScanlineLinesPerBlock(5),
            decodeBlock: decodePxr24Block
          }
        ],
        [
          6,
          {
            compressionId: 6,
            name: COMPRESSION_NAMES[6],
            linesPerBlock: getScanlineLinesPerBlock(6),
            decodeBlock: decodeB44Block
          }
        ],
        [
          7,
          {
            compressionId: 7,
            name: COMPRESSION_NAMES[7],
            linesPerBlock: getScanlineLinesPerBlock(7),
            decodeBlock: decodeB44Block
          }
        ],
        [
          8,
          {
            compressionId: 8,
            name: COMPRESSION_NAMES[8],
            linesPerBlock: getScanlineLinesPerBlock(8),
            decodeBlock: decodeDwaBlock
          }
        ],
        [
          9,
          {
            compressionId: 9,
            name: COMPRESSION_NAMES[9],
            linesPerBlock: getScanlineLinesPerBlock(9),
            decodeBlock: decodeDwaBlock
          }
        ]
      ]);
      function getReadCompressionHandler(compression) {
        return READ_COMPRESSION_HANDLERS.get(compression);
      }
      function getSupportedReadCompressionText() {
        return Array.from(READ_COMPRESSION_HANDLERS.values()).map((handler) => handler.name).join(", ");
      }
      var UINT32_MAX = 4294967295;
      var INV_UINT32_MAX = 1 / UINT32_MAX;
      function nowMs2() {
        return typeof performance !== "undefined" ? performance.now() : Date.now();
      }
      function emit2(onEvent, event) {
        onEvent?.(event);
      }
      function modulo4(value, base) {
        const result = value % base;
        return result < 0 ? result + base : result;
      }
      function firstSampleCoordinate4(min, sampling) {
        if (sampling <= 1) return min;
        const remainder = modulo4(min, sampling);
        return remainder === 0 ? min : min + (sampling - remainder);
      }
      function countSamplesInRange4(min, max, sampling) {
        if (sampling <= 0 || max < min) return 0;
        const first = firstSampleCoordinate4(min, sampling);
        if (first > max) return 0;
        return Math.floor((max - first) / sampling) + 1;
      }
      function isSampledCoordinate4(value, firstSample, sampling) {
        if (sampling <= 1) return true;
        if (value < firstSample) return false;
        return (value - firstSample) % sampling === 0;
      }
      function toNumberOffset(low, high) {
        if (high <= 2097151) {
          return high * 4294967296 + low;
        }
        const combined = BigInt(low) + (BigInt(high) << 32n);
        if (combined > BigInt(Number.MAX_SAFE_INTEGER)) {
          throw new ExrError("MALFORMED_OFFSET_TABLE", "Chunk offset exceeds safe integer range.", {
            offset: combined.toString()
          });
        }
        return Number(combined);
      }
      function buildChannelMeta(part) {
        if (!part.dataWindow) return [];
        const { xMin, xMax, yMin, yMax } = part.dataWindow;
        return part.channels.map((channel) => {
          const xSampling = channel.xSampling > 0 ? channel.xSampling : 1;
          const ySampling = channel.ySampling > 0 ? channel.ySampling : 1;
          const sampleOriginX = firstSampleCoordinate4(xMin, xSampling);
          const sampleOriginY = firstSampleCoordinate4(yMin, ySampling);
          const sampledWidth = countSamplesInRange4(xMin, xMax, xSampling);
          const sampledHeight = countSamplesInRange4(yMin, yMax, ySampling);
          const bytesPerSample = channel.pixelType === 1 ? 2 : 4;
          return {
            channel,
            pixelType: channel.pixelType,
            ySampling,
            bytesPerSample,
            rowByteLength: sampledWidth * bytesPerSample,
            sampledWidth,
            sampledHeight,
            sampleOriginX,
            sampleOriginY,
            data: new Float32Array(sampledWidth * sampledHeight)
          };
        });
      }
      function getExpectedUncompressedChunkSize(part, channelMeta, chunkY, linesInChunk) {
        if (!part.dataWindow) return 0;
        let expected = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          if (y < part.dataWindow.yMin) {
            continue;
          }
          for (const meta of channelMeta) {
            if (meta.sampledWidth === 0 || meta.sampledHeight === 0) {
              continue;
            }
            if (!isSampledCoordinate4(y, meta.sampleOriginY, meta.ySampling)) {
              continue;
            }
            expected += meta.rowByteLength;
          }
        }
        return expected;
      }
      function decodeRowIntoChannel(meta, blockData, blockPointer, rowOffset, blockView) {
        const destination = meta.data;
        const sampleCount = meta.sampledWidth;
        const sourceByteOffset = blockData.byteOffset + blockPointer;
        if (meta.pixelType === 1) {
          if ((sourceByteOffset & 1) === 0) {
            const source = new Uint16Array(blockData.buffer, sourceByteOffset, sampleCount);
            for (let i = 0; i < sampleCount; i++) {
              destination[rowOffset + i] = float16ToFloat32(source[i]);
            }
            return;
          }
          for (let i = 0; i < sampleCount; i++) {
            destination[rowOffset + i] = float16ToFloat32(
              blockView.getUint16(blockPointer + (i << 1), true)
            );
          }
          return;
        }
        if (meta.pixelType === 2) {
          if ((sourceByteOffset & 3) === 0) {
            const source = new Float32Array(blockData.buffer, sourceByteOffset, sampleCount);
            destination.set(source, rowOffset);
            return;
          }
          for (let i = 0; i < sampleCount; i++) {
            destination[rowOffset + i] = blockView.getFloat32(blockPointer + (i << 2), true);
          }
          return;
        }
        if ((sourceByteOffset & 3) === 0) {
          const source = new Uint32Array(blockData.buffer, sourceByteOffset, sampleCount);
          for (let i = 0; i < sampleCount; i++) {
            destination[rowOffset + i] = source[i] * INV_UINT32_MAX;
          }
          return;
        }
        for (let i = 0; i < sampleCount; i++) {
          destination[rowOffset + i] = blockView.getUint32(blockPointer + (i << 2), true) * INV_UINT32_MAX;
        }
      }
      function decodeExrPart(bufferInput, structure, options) {
        const buffer = toArrayBuffer(bufferInput);
        const onEvent = options.onEvent;
        const t0 = nowMs2();
        const partIndex = structure.parts.findIndex((part2) => part2.id === options.partId);
        if (partIndex < 0) {
          throw new ExrError("PART_NOT_FOUND", `Part ${options.partId} was not found in EXR structure.`, {
            partId: options.partId
          });
        }
        const part = structure.parts[partIndex];
        if (part.type === "tiledimage") {
          throw new ExrError("UNSUPPORTED_PART_TYPE", "Tiled EXR parts are not supported.", {
            partId: options.partId,
            type: part.type
          });
        }
        const compression = part.compression ?? 0;
        const compressionHandler = getReadCompressionHandler(compression);
        if (!compressionHandler) {
          throw new ExrError(
            "UNSUPPORTED_COMPRESSION",
            `Unsupported compression. Supported: ${getSupportedReadCompressionText()}.`,
            {
              partId: options.partId,
              compression
            }
          );
        }
        if (!part.dataWindow) {
          throw new ExrError("MISSING_DATA_WINDOW", "EXR part is missing required dataWindow.", {
            partId: options.partId
          });
        }
        const view = new DataView(buffer);
        const width = part.dataWindow.xMax - part.dataWindow.xMin + 1;
        const height = part.dataWindow.yMax - part.dataWindow.yMin + 1;
        const linesPerBlock = compressionHandler.linesPerBlock;
        const chunkCount = Math.ceil(height / linesPerBlock);
        emit2(onEvent, {
          phase: "decode",
          level: "info",
          code: "decode.setup",
          message: `Decoder setup for part ${part.id}.`,
          metrics: {
            partId: part.id,
            width,
            height,
            channels: part.channels.length,
            compression: compressionHandler.name || COMPRESSION_NAMES[compression] || "UNKNOWN",
            chunks: chunkCount
          }
        });
        let offsetTablePtr = structure.headerEndOffset;
        for (let i = 0; i < partIndex; i++) {
          const prior = structure.parts[i];
          if (!prior.dataWindow) continue;
          const priorHeight = prior.dataWindow.yMax - prior.dataWindow.yMin + 1;
          const priorChunks = Math.ceil(priorHeight / getScanlineLinesPerBlock(prior.compression ?? 0));
          offsetTablePtr += priorChunks * 8;
        }
        if (offsetTablePtr < 0 || offsetTablePtr + chunkCount * 8 > view.byteLength) {
          throw new ExrError("MALFORMED_OFFSET_TABLE", "Offset table is truncated or invalid.", {
            partId: options.partId,
            offsetTablePtr,
            chunkCount,
            size: view.byteLength
          });
        }
        const tOffsets = nowMs2();
        const chunkOffsets = new Array(chunkCount);
        for (let i = 0; i < chunkCount; i++) {
          const low = view.getUint32(offsetTablePtr + i * 8, true);
          const high = view.getUint32(offsetTablePtr + i * 8 + 4, true);
          chunkOffsets[i] = toNumberOffset(low, high);
        }
        emit2(onEvent, {
          phase: "decode",
          level: "info",
          code: "decode.offsets.read",
          message: "Read chunk offsets.",
          metrics: {
            partId: part.id,
            count: chunkOffsets.length,
            ms: (nowMs2() - tOffsets).toFixed(3)
          }
        });
        const channelMeta = buildChannelMeta(part);
        const zipScratch = {
          inflate: new Uint8Array(0),
          output: new Uint8Array(0)
        };
        const tDecode = nowMs2();
        let bytesRead = 0;
        for (let chunkIndex = 0; chunkIndex < chunkOffsets.length; chunkIndex++) {
          const chunkOffset = chunkOffsets[chunkIndex];
          const chunkHeaderSize = structure.isMultipart ? 12 : 8;
          if (chunkOffset < 0 || chunkOffset + chunkHeaderSize > view.byteLength) {
            throw new ExrError("MALFORMED_CHUNK", "Chunk header is outside file bounds.", {
              partId: part.id,
              chunkIndex,
              chunkOffset
            });
          }
          let chunkY = 0;
          let dataSize = 0;
          let dataPtr = chunkOffset;
          if (structure.isMultipart) {
            const partNumber = view.getInt32(chunkOffset, true);
            chunkY = view.getInt32(chunkOffset + 4, true);
            dataSize = view.getInt32(chunkOffset + 8, true);
            dataPtr = chunkOffset + 12;
            if (partNumber !== part.id) {
              emit2(onEvent, {
                phase: "decode",
                level: "warn",
                code: "decode.chunk.part_mismatch",
                message: "Skipped chunk whose part number did not match requested part.",
                metrics: {
                  chunkIndex,
                  expectedPart: part.id,
                  actualPart: partNumber
                }
              });
              continue;
            }
          } else {
            chunkY = view.getInt32(chunkOffset, true);
            dataSize = view.getInt32(chunkOffset + 4, true);
            dataPtr = chunkOffset + 8;
          }
          if (dataSize < 0 || dataPtr < 0 || dataPtr + dataSize > view.byteLength) {
            throw new ExrError("MALFORMED_CHUNK", "Chunk payload is outside file bounds.", {
              partId: part.id,
              chunkIndex,
              chunkY,
              dataPtr,
              dataSize
            });
          }
          const linesInChunk = Math.max(0, Math.min(linesPerBlock, part.dataWindow.yMax - chunkY + 1));
          const expectedUncompressedSize = getExpectedUncompressedChunkSize(
            part,
            channelMeta,
            chunkY,
            linesInChunk
          );
          const predecodedZipBlock = options.predecodedZipBlocks?.get(chunkIndex);
          const predecodedDwaBlock = options.predecodedDwaBlocks?.get(chunkIndex);
          const predecodedBlock = predecodedZipBlock ?? predecodedDwaBlock;
          const blockData = predecodedBlock ? predecodedBlock : dataSize === expectedUncompressedSize ? new Uint8Array(buffer, dataPtr, dataSize) : compressionHandler.decodeBlock({
            buffer,
            dataPtr,
            dataSize,
            expectedUncompressedSize,
            part,
            partId: part.id,
            chunkIndex,
            chunkY,
            linesInChunk,
            zipScratch: compression === 2 || compression === 3 ? zipScratch : void 0
          });
          bytesRead += dataSize;
          let blockPointer = 0;
          const blockView = new DataView(blockData.buffer, blockData.byteOffset, blockData.byteLength);
          for (let dy = 0; dy < linesInChunk; dy++) {
            const y = chunkY + dy;
            if (y < part.dataWindow.yMin) {
              continue;
            }
            for (const meta of channelMeta) {
              if (meta.sampledWidth === 0 || meta.sampledHeight === 0) {
                continue;
              }
              if (!isSampledCoordinate4(y, meta.sampleOriginY, meta.ySampling)) {
                continue;
              }
              const byteLength = meta.rowByteLength;
              if (blockPointer + byteLength > blockData.byteLength) {
                throw new ExrError("MALFORMED_CHUNK", "Chunk row data exceeded block payload bounds.", {
                  partId: part.id,
                  chunkIndex,
                  row: y,
                  channel: meta.channel.name,
                  blockPointer,
                  byteLength,
                  blockSize: blockData.byteLength
                });
              }
              const sampledRow = Math.floor((y - meta.sampleOriginY) / meta.ySampling);
              if (sampledRow < 0 || sampledRow >= meta.sampledHeight) {
                blockPointer += byteLength;
                continue;
              }
              const rowOffset = sampledRow * meta.sampledWidth;
              decodeRowIntoChannel(meta, blockData, blockPointer, rowOffset, blockView);
              blockPointer += byteLength;
            }
          }
          if (blockPointer < blockData.byteLength) {
            emit2(onEvent, {
              phase: "decode",
              level: "warn",
              code: "decode.chunk.trailing_bytes",
              message: "Chunk had trailing bytes after row decode.",
              metrics: {
                partId: part.id,
                chunkIndex,
                trailing: blockData.byteLength - blockPointer
              }
            });
          }
        }
        const decodedChannels = {};
        for (const meta of channelMeta) {
          decodedChannels[meta.channel.name] = {
            pixelType: meta.channel.pixelType,
            xSampling: meta.channel.xSampling,
            ySampling: meta.channel.ySampling,
            sampledWidth: meta.sampledWidth,
            sampledHeight: meta.sampledHeight,
            sampleOriginX: meta.sampleOriginX,
            sampleOriginY: meta.sampleOriginY,
            data: meta.data
          };
        }
        emit2(onEvent, {
          phase: "decode",
          level: "info",
          code: "decode.complete",
          message: `Decoded part ${part.id}.`,
          metrics: {
            partId: part.id,
            channels: Object.keys(decodedChannels).length,
            readKB: (bytesRead / 1024).toFixed(1),
            ms: (nowMs2() - tDecode).toFixed(3),
            totalMs: (nowMs2() - t0).toFixed(3)
          }
        });
        return {
          width,
          height,
          channels: decodedChannels
        };
      }
      function readExr(buffer, options = {}) {
        const structure = parseExrStructure(buffer, { onEvent: options.onEvent });
        const partId = options.partId ?? structure.parts[0]?.id ?? 0;
        const part = decodeExrPart(buffer, structure, {
          partId,
          predecodedZipBlocks: options.decode?.predecodedZipBlocks,
          predecodedDwaBlocks: options.decode?.predecodedDwaBlocks,
          onEvent: options.onEvent
        });
        return {
          structure,
          part,
          partId
        };
      }
      function modulo5(value, base) {
        const result = value % base;
        return result < 0 ? result + base : result;
      }
      function firstSampleCoordinate5(min, sampling) {
        if (sampling <= 1) return min;
        const remainder = modulo5(min, sampling);
        return remainder === 0 ? min : min + (sampling - remainder);
      }
      function countSamplesInRange5(min, max, sampling) {
        if (sampling <= 0 || max < min) return 0;
        const first = firstSampleCoordinate5(min, sampling);
        if (first > max) return 0;
        return Math.floor((max - first) / sampling) + 1;
      }
      function isSampledCoordinate5(value, firstSample, sampling) {
        if (sampling <= 1) return true;
        if (value < firstSample) return false;
        return (value - firstSample) % sampling === 0;
      }
      var B44_BLOCK_SIZE2 = 14;
      var B44A_BLOCK_MARKER = 252;
      var B44A_COMPRESSION = 7;
      function countSampledRowsInChunk(channel, chunkY, linesInChunk) {
        let rows = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          if (isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
            rows++;
          }
        }
        return rows;
      }
      function buildChunkChannelPlanes(raw, part, chunkY, linesInChunk) {
        const planes = part.channels.map((channel) => {
          const sampledRows = countSampledRowsInChunk(channel, chunkY, linesInChunk);
          return {
            channel,
            sampledRows,
            plane: new Uint8Array(channel.rowByteLength * sampledRows),
            writePtr: 0
          };
        });
        let rawPtr = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          for (let channelIndex = 0; channelIndex < part.channels.length; channelIndex++) {
            const plane = planes[channelIndex];
            const channel = plane.channel;
            if (!isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            const rowSize = channel.rowByteLength;
            if (rawPtr + rowSize > raw.byteLength) {
              throw new ExrError("ENCODING_FAILED", "Failed to split raw chunk into channel planes.", {
                consumed: rawPtr,
                expected: raw.byteLength,
                rowSize
              });
            }
            plane.plane.set(raw.subarray(rawPtr, rawPtr + rowSize), plane.writePtr);
            plane.writePtr += rowSize;
            rawPtr += rowSize;
          }
        }
        if (rawPtr !== raw.byteLength) {
          throw new ExrError("ENCODING_FAILED", "Raw chunk split consumed an unexpected number of bytes.", {
            consumed: rawPtr,
            expected: raw.byteLength
          });
        }
        return planes.map((plane) => ({
          channel: plane.channel,
          sampledRows: plane.sampledRows,
          plane: plane.plane
        }));
      }
      function transformHalfForB44(halfValue) {
        if ((halfValue & 31744) === 31744) {
          return 32768;
        }
        if ((halfValue & 32768) !== 0) {
          return ~halfValue & 65535;
        }
        return halfValue | 32768;
      }
      function convertLinearToB44Half(halfValue) {
        if ((halfValue & 31744) === 31744) {
          return 0;
        }
        if (halfValue >= 21900 && halfValue < 32768) {
          return 31743;
        }
        const linearValue = float16ToFloat32(halfValue);
        if (!Number.isFinite(linearValue)) {
          return 0;
        }
        const mapped = Math.exp(linearValue / 8);
        return float32ToFloat16(mapped);
      }
      function signedDelta16(current, previous) {
        const diff = current - previous & 65535;
        return diff >= 32768 ? diff - 65536 : diff;
      }
      function clampUint6(value) {
        if (value < 0) return 0;
        if (value > 63) return 63;
        return value | 0;
      }
      function packB44Block14(transformed) {
        const deltas = [
          signedDelta16(transformed[4], transformed[0]),
          signedDelta16(transformed[8], transformed[4]),
          signedDelta16(transformed[12], transformed[8]),
          signedDelta16(transformed[1], transformed[0]),
          signedDelta16(transformed[5], transformed[4]),
          signedDelta16(transformed[9], transformed[8]),
          signedDelta16(transformed[13], transformed[12]),
          signedDelta16(transformed[2], transformed[1]),
          signedDelta16(transformed[6], transformed[5]),
          signedDelta16(transformed[10], transformed[9]),
          signedDelta16(transformed[14], transformed[13]),
          signedDelta16(transformed[3], transformed[2]),
          signedDelta16(transformed[7], transformed[6]),
          signedDelta16(transformed[11], transformed[10]),
          signedDelta16(transformed[15], transformed[14])
        ];
        let shift = 0;
        for (; shift < 15; shift++) {
          const step2 = 1 << shift;
          const minDelta = -(32 * step2);
          const maxDelta = 31 * step2;
          const fits = deltas.every((delta) => delta >= minDelta && delta <= maxDelta);
          if (fits) break;
        }
        const step = 1 << shift;
        const bias = 32 * step;
        const q = deltas.map((delta) => clampUint6(Math.round((delta + bias) / step)));
        const out = new Uint8Array(B44_BLOCK_SIZE2);
        out[0] = transformed[0] >> 8 & 255;
        out[1] = transformed[0] & 255;
        out[2] = (shift & 63) << 2 | q[0] >> 4 & 3;
        out[3] = (q[0] & 15) << 4 | q[1] >> 2 & 15;
        out[4] = (q[1] & 3) << 6 | q[2] & 63;
        out[5] = (q[3] & 63) << 2 | q[4] >> 4 & 3;
        out[6] = (q[4] & 15) << 4 | q[5] >> 2 & 15;
        out[7] = (q[5] & 3) << 6 | q[6] & 63;
        out[8] = (q[7] & 63) << 2 | q[8] >> 4 & 3;
        out[9] = (q[8] & 15) << 4 | q[9] >> 2 & 15;
        out[10] = (q[9] & 3) << 6 | q[10] & 63;
        out[11] = (q[11] & 63) << 2 | q[12] >> 4 & 3;
        out[12] = (q[12] & 15) << 4 | q[13] >> 2 & 15;
        out[13] = (q[13] & 3) << 6 | q[14] & 63;
        return out;
      }
      function encodeHalfPlaneB44(plane, sampledWidth, sampledRows, compression, applyPLinear) {
        if (sampledWidth <= 0 || sampledRows <= 0) {
          return new Uint8Array(0);
        }
        const view = new DataView(plane.buffer, plane.byteOffset, plane.byteLength);
        const blocksX = Math.ceil(sampledWidth / 4);
        const blocksY = Math.ceil(sampledRows / 4);
        const out = [];
        const transformed = new Uint16Array(16);
        for (let blockY = 0; blockY < blocksY; blockY++) {
          const startY = blockY * 4;
          for (let blockX = 0; blockX < blocksX; blockX++) {
            const startX = blockX * 4;
            for (let row = 0; row < 4; row++) {
              const sourceY = Math.min(startY + row, sampledRows - 1);
              for (let col = 0; col < 4; col++) {
                const sourceX = Math.min(startX + col, sampledWidth - 1);
                const sampleIndex = sourceY * sampledWidth + sourceX;
                const sourceHalf = view.getUint16(sampleIndex * 2, true);
                const half = applyPLinear ? convertLinearToB44Half(sourceHalf) : sourceHalf;
                transformed[row * 4 + col] = transformHalfForB44(half);
              }
            }
            const first = transformed[0];
            let isFlat = true;
            for (let i = 1; i < transformed.length; i++) {
              if (transformed[i] !== first) {
                isFlat = false;
                break;
              }
            }
            if (compression === B44A_COMPRESSION && isFlat) {
              out.push(first >> 8 & 255, first & 255, B44A_BLOCK_MARKER);
              continue;
            }
            const block = packB44Block14(transformed);
            out.push(...block);
          }
        }
        return Uint8Array.from(out);
      }
      function encodeB44Chunk(raw, part, chunkY) {
        const linesInChunk = Math.max(0, Math.min(part.linesPerBlock, part.dataWindow.yMax - chunkY + 1));
        const channelPlanes = buildChunkChannelPlanes(raw, part, chunkY, linesInChunk);
        const out = [];
        for (const channelPlane of channelPlanes) {
          if (channelPlane.channel.pixelType === 1) {
            const encodedHalfPlane = encodeHalfPlaneB44(
              channelPlane.plane,
              channelPlane.channel.sampledWidth,
              channelPlane.sampledRows,
              part.compression,
              channelPlane.channel.pLinear !== 0
            );
            out.push(...encodedHalfPlane);
            continue;
          }
          out.push(...channelPlane.plane);
        }
        const encoded = Uint8Array.from(out);
        return encoded.byteLength >= raw.byteLength ? raw : encoded;
      }
      var USHORT_RANGE2 = 1 << 16;
      var BITMAP_SIZE2 = USHORT_RANGE2 >> 3;
      var HUF_ENCBITS3 = 16;
      var HUF_ENCSIZE3 = (1 << HUF_ENCBITS3) + 1;
      var SHORT_ZEROCODE_RUN3 = 59;
      var LONG_ZEROCODE_RUN3 = 63;
      var SHORTEST_LONG_RUN3 = 2 + LONG_ZEROCODE_RUN3 - SHORT_ZEROCODE_RUN3;
      var LONGEST_LONG_RUN = 255 + SHORTEST_LONG_RUN3;
      var NBITS2 = 16;
      var A_OFFSET2 = 1 << NBITS2 - 1;
      var M_OFFSET = 1 << NBITS2 - 1;
      var MOD_MASK2 = (1 << NBITS2) - 1;
      var MAX_SAFE_HUF_CODE_LENGTH = 30;
      var BitWriter = class {
        constructor() {
          __publicField(this, "bytes", []);
          __publicField(this, "bitBuffer", 0);
          __publicField(this, "bitCount", 0);
          __publicField(this, "bitLength", 0);
        }
        writeBits(nBits, bits) {
          if (nBits <= 0) {
            return;
          }
          const maskedBits = bits & (1 << nBits) - 1;
          this.bitBuffer = this.bitBuffer * 2 ** nBits + maskedBits;
          this.bitCount += nBits;
          this.bitLength += nBits;
          while (this.bitCount >= 8) {
            this.bitCount -= 8;
            this.bytes.push(Math.floor(this.bitBuffer / 2 ** this.bitCount) & 255);
          }
          if (this.bitCount === 0) {
            this.bitBuffer = 0;
          } else {
            this.bitBuffer &= (1 << this.bitCount) - 1;
          }
        }
        finish() {
          if (this.bitCount > 0) {
            this.bytes.push(this.bitBuffer << 8 - this.bitCount & 255);
            this.bitCount = 0;
            this.bitBuffer = 0;
          }
          return {
            bytes: Uint8Array.from(this.bytes),
            bitLength: this.bitLength
          };
        }
      };
      function uint162(value) {
        return value & 65535;
      }
      function int162(value) {
        const clamped = uint162(value);
        return clamped > 32767 ? clamped - 65536 : clamped;
      }
      function wenc14(a, b) {
        const as = int162(a);
        const bs = int162(b);
        const ms = as + bs >> 1;
        const ds = as - bs;
        return {
          l: uint162(ms),
          h: uint162(ds)
        };
      }
      function wenc16(a, b) {
        const ao = uint162(a) + A_OFFSET2 & MOD_MASK2;
        let m = ao + uint162(b) >> 1;
        let d = ao - uint162(b);
        if (d < 0) {
          m = m + M_OFFSET & MOD_MASK2;
        }
        d &= MOD_MASK2;
        return {
          l: uint162(m),
          h: uint162(d)
        };
      }
      function wav2Encode(buffer, channelOffset, nx, ox, ny, oy, maxValue) {
        if (nx <= 0 || ny <= 0) {
          return;
        }
        const wavelet14 = maxValue < 1 << 14;
        const minDim = nx > ny ? ny : nx;
        let p = 1;
        let p2 = 2;
        while (p2 <= minDim) {
          let py = 0;
          const ey = oy * (ny - p2);
          const oy1 = oy * p;
          const oy2 = oy * p2;
          const ox1 = ox * p;
          const ox2 = ox * p2;
          for (; py <= ey; py += oy2) {
            let px = py;
            const ex = py + ox * (nx - p2);
            for (; px <= ex; px += ox2) {
              const p01 = px + ox1;
              const p10 = px + oy1;
              const p11 = p10 + ox1;
              if (wavelet14) {
                const r00 = wenc14(buffer[channelOffset + px], buffer[channelOffset + p01]);
                const r10 = wenc14(buffer[channelOffset + p10], buffer[channelOffset + p11]);
                const top = wenc14(r00.l, r10.l);
                const bottom = wenc14(r00.h, r10.h);
                buffer[channelOffset + px] = top.l;
                buffer[channelOffset + p10] = top.h;
                buffer[channelOffset + p01] = bottom.l;
                buffer[channelOffset + p11] = bottom.h;
              } else {
                const r00 = wenc16(buffer[channelOffset + px], buffer[channelOffset + p01]);
                const r10 = wenc16(buffer[channelOffset + p10], buffer[channelOffset + p11]);
                const top = wenc16(r00.l, r10.l);
                const bottom = wenc16(r00.h, r10.h);
                buffer[channelOffset + px] = top.l;
                buffer[channelOffset + p10] = top.h;
                buffer[channelOffset + p01] = bottom.l;
                buffer[channelOffset + p11] = bottom.h;
              }
            }
            if (nx & p) {
              const p10 = px + oy1;
              const result = wavelet14 ? wenc14(buffer[channelOffset + px], buffer[channelOffset + p10]) : wenc16(buffer[channelOffset + px], buffer[channelOffset + p10]);
              buffer[channelOffset + px] = result.l;
              buffer[channelOffset + p10] = result.h;
            }
          }
          if (ny & p) {
            let px = py;
            const ex = py + ox * (nx - p2);
            for (; px <= ex; px += ox2) {
              const p01 = px + ox1;
              const result = wavelet14 ? wenc14(buffer[channelOffset + px], buffer[channelOffset + p01]) : wenc16(buffer[channelOffset + px], buffer[channelOffset + p01]);
              buffer[channelOffset + px] = result.l;
              buffer[channelOffset + p01] = result.h;
            }
          }
          p = p2;
          p2 <<= 1;
        }
      }
      function bitmapFromData(data) {
        const bitmap = new Uint8Array(BITMAP_SIZE2);
        let minNonZero = BITMAP_SIZE2 - 1;
        let maxNonZero = 0;
        for (let i = 0; i < data.length; i++) {
          const value = data[i];
          bitmap[value >> 3] |= 1 << (value & 7);
        }
        bitmap[0] &= ~1;
        for (let i = 0; i < BITMAP_SIZE2; i++) {
          if (bitmap[i] !== 0) {
            if (i < minNonZero) minNonZero = i;
            if (i > maxNonZero) maxNonZero = i;
          }
        }
        return { bitmap, minNonZero, maxNonZero };
      }
      function forwardLutFromBitmap(bitmap) {
        const lut = new Uint16Array(USHORT_RANGE2);
        let k = 0;
        for (let i = 0; i < USHORT_RANGE2; i++) {
          if (i === 0 || (bitmap[i >> 3] & 1 << (i & 7)) !== 0) {
            lut[i] = k++;
          } else {
            lut[i] = 0;
          }
        }
        return { lut, maxValue: k - 1 };
      }
      function applyLut2(lut, data) {
        for (let i = 0; i < data.length; i++) {
          data[i] = lut[data[i]];
        }
      }
      function countSampledRowsInChunk2(channel, chunkY, linesInChunk) {
        let rows = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          if (isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
            rows++;
          }
        }
        return rows;
      }
      function buildChannelLayouts2(part, chunkY, linesInChunk) {
        const layouts = [];
        let totalWords = 0;
        for (const channel of part.channels) {
          const sampledRows = countSampledRowsInChunk2(channel, chunkY, linesInChunk);
          const wordsPerSample = channel.pixelType === 1 ? 1 : 2;
          const wordsPerRow = channel.sampledWidth * wordsPerSample;
          const wordCount = wordsPerRow * sampledRows;
          layouts.push({
            channel,
            sampledWidth: channel.sampledWidth,
            sampledRows,
            wordsPerSample,
            wordsPerRow,
            wordStart: totalWords,
            wordEnd: totalWords + wordCount,
            wordCursor: totalWords
          });
          totalWords += wordCount;
        }
        return { layouts, totalWords };
      }
      function rawToWordPlanes(raw, part, chunkY, linesInChunk, layouts, totalWords) {
        const out = new Uint16Array(totalWords);
        const rawView = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
        let rawPtr = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          for (const layout of layouts) {
            const channel = layout.channel;
            if (!isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            const rowByteLength = channel.rowByteLength;
            if (rawPtr + rowByteLength > raw.byteLength) {
              throw new ExrError(
                "ENCODING_FAILED",
                "Failed to split raw PIZ chunk into channel word planes.",
                {
                  consumed: rawPtr,
                  expected: raw.byteLength,
                  rowByteLength
                }
              );
            }
            const rowWordLength = layout.wordsPerRow;
            if (layout.wordCursor + rowWordLength > layout.wordEnd) {
              throw new ExrError("ENCODING_FAILED", "PIZ channel plane cursor exceeded expected bounds.", {
                channel: channel.name,
                cursor: layout.wordCursor,
                rowWordLength,
                wordEnd: layout.wordEnd
              });
            }
            for (let i = 0; i < rowWordLength; i++) {
              out[layout.wordCursor + i] = rawView.getUint16(rawPtr + i * 2, true);
            }
            layout.wordCursor += rowWordLength;
            rawPtr += rowByteLength;
          }
        }
        if (rawPtr !== raw.byteLength) {
          throw new ExrError("ENCODING_FAILED", "PIZ raw split consumed an unexpected number of bytes.", {
            consumed: rawPtr,
            expected: raw.byteLength
          });
        }
        for (const layout of layouts) {
          if (layout.wordCursor !== layout.wordEnd) {
            throw new ExrError("ENCODING_FAILED", "PIZ channel plane fill did not reach expected bounds.", {
              channel: layout.channel.name,
              cursor: layout.wordCursor,
              wordEnd: layout.wordEnd
            });
          }
        }
        return out;
      }
      function swapHeapEntries(heap, i, j) {
        const temp = heap[i];
        heap[i] = heap[j];
        heap[j] = temp;
      }
      function compareNodes(a, b) {
        if (a.frequency !== b.frequency) {
          return a.frequency - b.frequency;
        }
        return a.tieBreaker - b.tieBreaker;
      }
      function heapPush(heap, nodes, nodeIndex) {
        heap.push(nodeIndex);
        let i = heap.length - 1;
        while (i > 0) {
          const parent = i - 1 >> 1;
          if (compareNodes(nodes[heap[parent]], nodes[heap[i]]) <= 0) {
            break;
          }
          swapHeapEntries(heap, parent, i);
          i = parent;
        }
      }
      function heapPop(heap, nodes) {
        const root = heap[0];
        const last = heap.pop();
        if (heap.length === 0 || last === void 0) {
          return root;
        }
        heap[0] = last;
        let i = 0;
        let siftDown = true;
        while (siftDown) {
          const left = i * 2 + 1;
          const right = left + 1;
          let smallest = i;
          if (left < heap.length && compareNodes(nodes[heap[left]], nodes[heap[smallest]]) < 0) {
            smallest = left;
          }
          if (right < heap.length && compareNodes(nodes[heap[right]], nodes[heap[smallest]]) < 0) {
            smallest = right;
          }
          if (smallest === i) {
            siftDown = false;
            continue;
          }
          swapHeapEntries(heap, i, smallest);
          i = smallest;
        }
        return root;
      }
      function buildHuffmanCodeLengths(frequencies, minSymbol, maxSymbol) {
        const nodes = [];
        const heap = [];
        let nextNodeId = 0;
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const frequency = frequencies[symbol];
          if (frequency === 0) {
            continue;
          }
          const node = {
            index: nodes.length,
            frequency,
            symbol,
            left: -1,
            right: -1,
            tieBreaker: nextNodeId++
          };
          nodes.push(node);
          heapPush(heap, nodes, node.index);
        }
        if (heap.length === 0) {
          return null;
        }
        if (heap.length === 1) {
          const lengths2 = new Uint8Array(HUF_ENCSIZE3);
          lengths2[nodes[heap[0]].symbol] = 1;
          return lengths2;
        }
        while (heap.length > 1) {
          const leftIndex = heapPop(heap, nodes);
          const rightIndex = heapPop(heap, nodes);
          const left = nodes[leftIndex];
          const right = nodes[rightIndex];
          const parent = {
            index: nodes.length,
            frequency: left.frequency + right.frequency,
            symbol: -1,
            left: leftIndex,
            right: rightIndex,
            tieBreaker: nextNodeId++
          };
          nodes.push(parent);
          heapPush(heap, nodes, parent.index);
        }
        const root = heap[0];
        const lengths = new Uint8Array(HUF_ENCSIZE3);
        const stack = [{ nodeIndex: root, depth: 0 }];
        while (stack.length > 0) {
          const current = stack.pop();
          if (!current) {
            continue;
          }
          const node = nodes[current.nodeIndex];
          if (node.symbol >= 0) {
            lengths[node.symbol] = current.depth === 0 ? 1 : current.depth;
            continue;
          }
          if (node.right >= 0) {
            stack.push({ nodeIndex: node.right, depth: current.depth + 1 });
          }
          if (node.left >= 0) {
            stack.push({ nodeIndex: node.left, depth: current.depth + 1 });
          }
        }
        let maxLength = 0;
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          if (lengths[symbol] > maxLength) {
            maxLength = lengths[symbol];
          }
        }
        if (maxLength <= 0 || maxLength > 58 || maxLength > MAX_SAFE_HUF_CODE_LENGTH) {
          return null;
        }
        return lengths;
      }
      function buildCanonicalCodes(lengths, minSymbol, maxSymbol) {
        const counts = new Uint32Array(59);
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const length = lengths[symbol];
          if (length >= counts.length) {
            return null;
          }
          counts[length] += 1;
        }
        let code = 0;
        for (let i = counts.length - 1; i > 0; i--) {
          const nextCode = code + counts[i] >> 1;
          counts[i] = code;
          code = nextCode;
        }
        const codes = new Uint32Array(HUF_ENCSIZE3);
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const length = lengths[symbol];
          if (length > 0) {
            codes[symbol] = counts[length]++;
          }
        }
        return codes;
      }
      function hufPackEncTable(lengths, minSymbol, maxSymbol) {
        const writer = new BitWriter();
        for (let symbol = minSymbol; symbol <= maxSymbol; symbol++) {
          const length = lengths[symbol];
          if (length === 0) {
            let zeroRun = 1;
            while (symbol < maxSymbol && zeroRun < LONGEST_LONG_RUN && lengths[symbol + 1] === 0) {
              symbol++;
              zeroRun++;
            }
            if (zeroRun >= 2) {
              if (zeroRun >= SHORTEST_LONG_RUN3) {
                writer.writeBits(6, LONG_ZEROCODE_RUN3);
                writer.writeBits(8, zeroRun - SHORTEST_LONG_RUN3);
              } else {
                writer.writeBits(6, SHORT_ZEROCODE_RUN3 + zeroRun - 2);
              }
              continue;
            }
          }
          writer.writeBits(6, length);
        }
        return writer.finish().bytes;
      }
      function hufEncodeData(values, lengths, codes, runLengthSymbol) {
        if (values.length === 0) {
          return { bytes: new Uint8Array(0), nBits: 0 };
        }
        const runLengthCodeLength = lengths[runLengthSymbol];
        const runLengthCode = codes[runLengthSymbol];
        if (runLengthCodeLength === 0) {
          return null;
        }
        const writer = new BitWriter();
        function emitSymbolRun(symbol2, runCount2) {
          const symbolCodeLength = lengths[symbol2];
          const symbolCode = codes[symbol2];
          if (symbolCodeLength === 0) {
            return false;
          }
          if (symbolCodeLength + runLengthCodeLength + 8 < symbolCodeLength * runCount2) {
            writer.writeBits(symbolCodeLength, symbolCode);
            writer.writeBits(runLengthCodeLength, runLengthCode);
            writer.writeBits(8, runCount2);
            return true;
          }
          for (let count = runCount2; count >= 0; count--) {
            writer.writeBits(symbolCodeLength, symbolCode);
          }
          return true;
        }
        let symbol = values[0];
        let runCount = 0;
        for (let i = 1; i < values.length; i++) {
          const next = values[i];
          if (runCount === 255 || symbol !== next) {
            if (!emitSymbolRun(symbol, runCount)) {
              return null;
            }
            symbol = next;
            runCount = 0;
          } else {
            runCount++;
          }
        }
        if (!emitSymbolRun(symbol, runCount)) {
          return null;
        }
        const result = writer.finish();
        return { bytes: result.bytes, nBits: result.bitLength };
      }
      function encodeHuffman(values) {
        if (values.length === 0) {
          return {
            minSymbol: 0,
            maxSymbol: 0,
            tableBytes: new Uint8Array(0),
            nBits: 0,
            dataBytes: new Uint8Array(0)
          };
        }
        const frequencies = new Uint32Array(HUF_ENCSIZE3);
        let minSymbol = HUF_ENCSIZE3;
        let maxDataSymbol = 0;
        for (let i = 0; i < values.length; i++) {
          const symbol = values[i];
          frequencies[symbol] += 1;
          if (symbol < minSymbol) minSymbol = symbol;
          if (symbol > maxDataSymbol) maxDataSymbol = symbol;
        }
        const runLengthSymbol = maxDataSymbol + 1;
        if (runLengthSymbol >= HUF_ENCSIZE3) {
          return null;
        }
        frequencies[runLengthSymbol] = 1;
        if (runLengthSymbol < minSymbol) {
          minSymbol = runLengthSymbol;
        }
        const maxSymbol = runLengthSymbol;
        const lengths = buildHuffmanCodeLengths(frequencies, minSymbol, maxSymbol);
        if (!lengths) {
          return null;
        }
        const codes = buildCanonicalCodes(lengths, minSymbol, maxSymbol);
        if (!codes) {
          return null;
        }
        const tableBytes = hufPackEncTable(lengths, minSymbol, maxSymbol);
        const encodedData = hufEncodeData(values, lengths, codes, runLengthSymbol);
        if (!encodedData) {
          return null;
        }
        return {
          minSymbol,
          maxSymbol,
          tableBytes,
          nBits: encodedData.nBits,
          dataBytes: encodedData.bytes
        };
      }
      function buildHuffmanPayload(values) {
        const huffman = encodeHuffman(values);
        if (!huffman) {
          return null;
        }
        const totalLength = 20 + huffman.tableBytes.byteLength + huffman.dataBytes.byteLength;
        const out = new Uint8Array(totalLength);
        const view = new DataView(out.buffer);
        view.setUint32(0, huffman.minSymbol, true);
        view.setUint32(4, huffman.maxSymbol, true);
        view.setUint32(8, huffman.tableBytes.byteLength, true);
        view.setUint32(12, huffman.nBits, true);
        view.setUint32(16, 0, true);
        out.set(huffman.tableBytes, 20);
        out.set(huffman.dataBytes, 20 + huffman.tableBytes.byteLength);
        return out;
      }
      function buildPizPayload(raw, part, chunkY) {
        const linesInChunk = Math.max(0, Math.min(part.linesPerBlock, part.dataWindow.yMax - chunkY + 1));
        const { layouts, totalWords } = buildChannelLayouts2(part, chunkY, linesInChunk);
        if (totalWords === 0) {
          return new Uint8Array(0);
        }
        const words = rawToWordPlanes(raw, part, chunkY, linesInChunk, layouts, totalWords);
        const { bitmap, minNonZero, maxNonZero } = bitmapFromData(words);
        const { lut, maxValue } = forwardLutFromBitmap(bitmap);
        applyLut2(lut, words);
        for (const layout of layouts) {
          for (let component = 0; component < layout.wordsPerSample; component++) {
            wav2Encode(
              words,
              layout.wordStart + component,
              layout.sampledWidth,
              layout.wordsPerSample,
              layout.sampledRows,
              layout.sampledWidth * layout.wordsPerSample,
              maxValue
            );
          }
        }
        const huffmanPayload = buildHuffmanPayload(words);
        if (!huffmanPayload) {
          return null;
        }
        const bitmapLength = minNonZero <= maxNonZero ? maxNonZero - minNonZero + 1 : 0;
        const payloadLength = 4 + bitmapLength + 4 + huffmanPayload.byteLength;
        const payload = new Uint8Array(payloadLength);
        const view = new DataView(payload.buffer);
        view.setUint16(0, minNonZero, true);
        view.setUint16(2, maxNonZero, true);
        let offset = 4;
        if (bitmapLength > 0) {
          payload.set(bitmap.subarray(minNonZero, maxNonZero + 1), offset);
          offset += bitmapLength;
        }
        view.setUint32(offset, huffmanPayload.byteLength, true);
        offset += 4;
        payload.set(huffmanPayload, offset);
        return payload;
      }
      function encodePizChunk(raw, part, chunkY) {
        if (raw.byteLength === 0) {
          return raw;
        }
        const encoded = buildPizPayload(raw, part, chunkY);
        if (!encoded || encoded.byteLength >= raw.byteLength) {
          return raw;
        }
        return encoded;
      }
      var import_fflate4 = require_browser();
      function floatBitsToFloat24Bits(bits) {
        const sign = bits & 2147483648;
        const exponent = bits & 2139095040;
        const mantissa = bits & 8388607;
        let reduced = 0;
        if (exponent === 2139095040) {
          if (mantissa !== 0) {
            const shrunkMantissa = mantissa >>> 8;
            reduced = exponent >>> 8 | shrunkMantissa | (shrunkMantissa === 0 ? 1 : 0);
          } else {
            reduced = exponent >>> 8;
          }
        } else {
          reduced = (exponent | mantissa) + (mantissa & 128) >>> 8;
          if (reduced >= 8355840) {
            reduced = (exponent | mantissa) >>> 8;
          }
        }
        return (sign >>> 8 | reduced) >>> 0;
      }
      function encodePxr24Chunk(raw, part, chunkY) {
        const out = [];
        const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
        let rawPtr = 0;
        for (let dy = 0; dy < part.linesPerBlock; dy++) {
          const y = chunkY + dy;
          if (y > part.dataWindow.yMax) break;
          for (const channel of part.channels) {
            if (!isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            const count = channel.sampledWidth;
            if (channel.pixelType === 1) {
              const p02 = new Uint8Array(count);
              const p12 = new Uint8Array(count);
              let prev2 = 0;
              for (let i = 0; i < count; i++) {
                const pixel = view.getUint16(rawPtr, true);
                rawPtr += 2;
                const diff = pixel - prev2 >>> 0;
                prev2 = pixel;
                p02[i] = diff >>> 8 & 255;
                p12[i] = diff & 255;
              }
              out.push(...p02, ...p12);
              continue;
            }
            if (channel.pixelType === 0) {
              const p02 = new Uint8Array(count);
              const p12 = new Uint8Array(count);
              const p22 = new Uint8Array(count);
              const p3 = new Uint8Array(count);
              let prev2 = 0;
              for (let i = 0; i < count; i++) {
                const pixel = view.getUint32(rawPtr, true);
                rawPtr += 4;
                const diff = pixel - prev2 >>> 0;
                prev2 = pixel;
                p02[i] = diff >>> 24 & 255;
                p12[i] = diff >>> 16 & 255;
                p22[i] = diff >>> 8 & 255;
                p3[i] = diff & 255;
              }
              out.push(...p02, ...p12, ...p22, ...p3);
              continue;
            }
            const p0 = new Uint8Array(count);
            const p1 = new Uint8Array(count);
            const p2 = new Uint8Array(count);
            let prev = 0;
            for (let i = 0; i < count; i++) {
              const bits = view.getUint32(rawPtr, true);
              rawPtr += 4;
              const pixel24 = floatBitsToFloat24Bits(bits);
              const diff = pixel24 - prev >>> 0;
              prev = pixel24;
              p0[i] = diff >>> 16 & 255;
              p1[i] = diff >>> 8 & 255;
              p2[i] = diff & 255;
            }
            out.push(...p0, ...p1, ...p2);
          }
        }
        if (rawPtr !== raw.byteLength) {
          throw new ExrError("ENCODING_FAILED", "PXR24 encoder consumed an unexpected raw block length.", {
            consumed: rawPtr,
            expected: raw.byteLength
          });
        }
        const packed = Uint8Array.from(out);
        const encoded = (0, import_fflate4.zlibSync)(packed);
        return encoded.byteLength >= raw.byteLength ? raw : encoded;
      }
      function interleave(data) {
        const length = data.length;
        const half = Math.floor((length + 1) / 2);
        const out = new Uint8Array(length);
        let even = 0;
        let odd = half;
        for (let i = 0; i < length; i++) {
          if ((i & 1) === 0) {
            out[even++] = data[i];
          } else {
            out[odd++] = data[i];
          }
        }
        return out;
      }
      function applyPredictor(data) {
        if (data.length === 0) return data;
        const out = new Uint8Array(data.length);
        out[0] = data[0];
        for (let i = 1; i < data.length; i++) {
          out[i] = data[i] - data[i - 1] + 128 & 255;
        }
        return out;
      }
      function rleCompress(data) {
        const out = [];
        const end = data.length;
        let runs = 0;
        let rune = runs + 1;
        while (runs < end) {
          let count = 0;
          while (rune < end && data[runs] === data[rune] && count < 127) {
            rune++;
            count++;
          }
          if (count >= 2) {
            out.push(count & 255);
            out.push(data[runs]);
            runs = rune;
          } else {
            count++;
            while (rune < end && (rune + 1 >= end || data[rune] !== data[rune + 1] || rune + 2 >= end || data[rune + 1] !== data[rune + 2]) && count < 127) {
              count++;
              rune++;
            }
            out.push(-count & 255);
            while (runs < rune) {
              out.push(data[runs++]);
            }
          }
          rune++;
        }
        return Uint8Array.from(out);
      }
      function encodeRleChunk(raw) {
        const encoded = rleCompress(applyPredictor(interleave(raw)));
        return encoded.byteLength >= raw.byteLength ? raw : encoded;
      }
      var import_fflate5 = require_browser();
      function encodeZipChunk(raw) {
        const encoded = (0, import_fflate5.zlibSync)(applyPredictor(interleave(raw)));
        return encoded.byteLength >= raw.byteLength ? raw : encoded;
      }
      var NO_COMPRESSION = 0;
      var RLE_COMPRESSION = 1;
      var ZIPS_COMPRESSION = 2;
      var ZIP_COMPRESSION = 3;
      var PIZ_COMPRESSION = 4;
      var PXR24_COMPRESSION = 5;
      var B44_COMPRESSION = 6;
      var B44A_COMPRESSION2 = 7;
      var SUPPORTED_WRITE_COMPRESSION_TEXT = "NO/RLE/ZIPS/ZIP/PIZ/PXR24/B44/B44A";
      var WRITE_COMPRESSION_HANDLERS = /* @__PURE__ */ new Map([
        [
          NO_COMPRESSION,
          {
            compressionId: NO_COMPRESSION,
            name: "NO_COMPRESSION",
            linesPerBlock: 1,
            encodeChunk: (raw) => raw
          }
        ],
        [
          RLE_COMPRESSION,
          {
            compressionId: RLE_COMPRESSION,
            name: "RLE_COMPRESSION",
            linesPerBlock: 1,
            encodeChunk: (raw) => encodeRleChunk(raw)
          }
        ],
        [
          ZIPS_COMPRESSION,
          {
            compressionId: ZIPS_COMPRESSION,
            name: "ZIPS_COMPRESSION",
            linesPerBlock: 1,
            encodeChunk: (raw) => encodeZipChunk(raw)
          }
        ],
        [
          ZIP_COMPRESSION,
          {
            compressionId: ZIP_COMPRESSION,
            name: "ZIP_COMPRESSION",
            linesPerBlock: 16,
            encodeChunk: (raw) => encodeZipChunk(raw)
          }
        ],
        [
          PIZ_COMPRESSION,
          {
            compressionId: PIZ_COMPRESSION,
            name: "PIZ_COMPRESSION",
            linesPerBlock: 32,
            encodeChunk: (raw, part, chunkY) => encodePizChunk(raw, part, chunkY)
          }
        ],
        [
          PXR24_COMPRESSION,
          {
            compressionId: PXR24_COMPRESSION,
            name: "PXR24_COMPRESSION",
            linesPerBlock: 16,
            encodeChunk: (raw, part, chunkY) => encodePxr24Chunk(raw, part, chunkY)
          }
        ],
        [
          B44_COMPRESSION,
          {
            compressionId: B44_COMPRESSION,
            name: "B44_COMPRESSION",
            linesPerBlock: 32,
            encodeChunk: (raw, part, chunkY) => encodeB44Chunk(raw, part, chunkY)
          }
        ],
        [
          B44A_COMPRESSION2,
          {
            compressionId: B44A_COMPRESSION2,
            name: "B44A_COMPRESSION",
            linesPerBlock: 32,
            encodeChunk: (raw, part, chunkY) => encodeB44Chunk(raw, part, chunkY)
          }
        ]
      ]);
      function getWriteCompressionHandler(compression) {
        return WRITE_COMPRESSION_HANDLERS.get(compression);
      }
      var EXR_VERSION = 2;
      var EXR_MULTIPART_FLAG = 16;
      var UINT32_MAX2 = 4294967295;
      var UTF8_ENCODER = new TextEncoder();
      var RESERVED_ATTRIBUTE_NAMES = /* @__PURE__ */ new Set([
        "channels",
        "compression",
        "dataWindow",
        "displayWindow",
        "lineOrder",
        "name",
        "type"
      ]);
      var CHROMATICITY_FIELDS = [
        "redX",
        "redY",
        "greenX",
        "greenY",
        "blueX",
        "blueY",
        "whiteX",
        "whiteY"
      ];
      var ByteWriter = class {
        constructor() {
          __publicField(this, "bytes", []);
        }
        get length() {
          return this.bytes.length;
        }
        writeUint8(value) {
          this.bytes.push(value & 255);
        }
        writeInt32(value) {
          const v = value | 0;
          this.bytes.push(v & 255, v >> 8 & 255, v >> 16 & 255, v >> 24 & 255);
        }
        writeUint32(value) {
          const v = value >>> 0;
          this.bytes.push(v & 255, v >> 8 & 255, v >> 16 & 255, v >> 24 & 255);
        }
        writeBytes(bytes) {
          for (let i = 0; i < bytes.length; i++) {
            this.bytes.push(bytes[i]);
          }
        }
        writeCString(text) {
          const encoded = UTF8_ENCODER.encode(text);
          this.writeBytes(encoded);
          this.writeUint8(0);
        }
        patchUint64LE(offset, value) {
          if (!Number.isFinite(value) || value < 0) {
            throw new ExrError("ENCODING_FAILED", "Attempted to patch an invalid chunk offset.", {
              offset
            });
          }
          const low = value >>> 0;
          const high = Math.floor(value / 4294967296) >>> 0;
          this.patchUint32LE(offset, low);
          this.patchUint32LE(offset + 4, high);
        }
        toUint8Array() {
          return Uint8Array.from(this.bytes);
        }
        patchUint32LE(offset, value) {
          if (offset < 0 || offset + 4 > this.bytes.length) {
            throw new ExrError("ENCODING_FAILED", "Failed to patch bytes outside output bounds.", {
              offset,
              size: this.bytes.length
            });
          }
          const v = value >>> 0;
          this.bytes[offset + 0] = v & 255;
          this.bytes[offset + 1] = v >> 8 & 255;
          this.bytes[offset + 2] = v >> 16 & 255;
          this.bytes[offset + 3] = v >> 24 & 255;
        }
      };
      function nowMs3() {
        return typeof performance !== "undefined" ? performance.now() : Date.now();
      }
      function emit3(onEvent, event) {
        onEvent?.(event);
      }
      function ensureFiniteInteger(value, field, details) {
        if (!Number.isFinite(value) || !Number.isInteger(value)) {
          throw new ExrError("INVALID_WRITE_INPUT", `Expected integer value for ${field}.`, details);
        }
      }
      function ensureWindow(window, field, partId) {
        ensureFiniteInteger(window.xMin, `${field}.xMin`, { partId });
        ensureFiniteInteger(window.yMin, `${field}.yMin`, { partId });
        ensureFiniteInteger(window.xMax, `${field}.xMax`, { partId });
        ensureFiniteInteger(window.yMax, `${field}.yMax`, { partId });
        if (window.xMax < window.xMin || window.yMax < window.yMin) {
          throw new ExrError("INVALID_WRITE_INPUT", `${field} has invalid extents.`, {
            partId,
            xMin: window.xMin,
            yMin: window.yMin,
            xMax: window.xMax,
            yMax: window.yMax
          });
        }
        return window;
      }
      function unsupportedCompressionError(compression) {
        return new ExrError(
          "UNSUPPORTED_WRITE_COMPRESSION",
          `Writer currently supports ${SUPPORTED_WRITE_COMPRESSION_TEXT} compression only.`,
          { compression }
        );
      }
      function normalizeChannel(channel, partId, dataWindow) {
        if (!channel.name) {
          throw new ExrError("INVALID_WRITE_INPUT", "Channel name must be non-empty.", { partId });
        }
        const pixelType = channel.pixelType;
        if (pixelType !== 0 && pixelType !== 1 && pixelType !== 2) {
          throw new ExrError(
            "INVALID_WRITE_INPUT",
            `Unsupported channel pixel type for ${channel.name}.`,
            {
              partId
            }
          );
        }
        const xSampling = channel.xSampling ?? 1;
        const ySampling = channel.ySampling ?? 1;
        ensureFiniteInteger(xSampling, `${channel.name}.xSampling`, { partId });
        ensureFiniteInteger(ySampling, `${channel.name}.ySampling`, { partId });
        if (xSampling <= 0 || ySampling <= 0) {
          throw new ExrError("INVALID_WRITE_INPUT", `Sampling must be positive for ${channel.name}.`, {
            partId
          });
        }
        const pLinear = channel.pLinear ?? 0;
        ensureFiniteInteger(pLinear, `${channel.name}.pLinear`, { partId });
        const sampleOriginX = firstSampleCoordinate5(dataWindow.xMin, xSampling);
        const sampleOriginY = firstSampleCoordinate5(dataWindow.yMin, ySampling);
        const sampledWidth = countSamplesInRange5(dataWindow.xMin, dataWindow.xMax, xSampling);
        const sampledHeight = countSamplesInRange5(dataWindow.yMin, dataWindow.yMax, ySampling);
        const expectedLength = sampledWidth * sampledHeight;
        if (!(channel.data instanceof Float32Array)) {
          throw new ExrError(
            "INVALID_WRITE_INPUT",
            `Channel ${channel.name} data must be Float32Array.`,
            {
              partId
            }
          );
        }
        if (channel.data.length !== expectedLength) {
          throw new ExrError("INVALID_WRITE_INPUT", `Channel ${channel.name} has invalid data length.`, {
            partId,
            expected: expectedLength,
            actual: channel.data.length
          });
        }
        const bytesPerSample = pixelType === 1 ? 2 : 4;
        return {
          name: channel.name,
          pixelType,
          pLinear,
          xSampling,
          ySampling,
          sampleOriginX,
          sampleOriginY,
          sampledWidth,
          sampledHeight,
          rowByteLength: sampledWidth * bytesPerSample,
          data: channel.data
        };
      }
      function normalizeParts(input) {
        if (!input || !Array.isArray(input.parts) || input.parts.length === 0) {
          throw new ExrError("INVALID_WRITE_INPUT", "writeExr requires at least one part.", {});
        }
        const isMultipart = input.parts.length > 1;
        return input.parts.map((part, index) => {
          if (!part || !Array.isArray(part.channels) || part.channels.length === 0) {
            throw new ExrError("INVALID_WRITE_INPUT", "Each part must contain at least one channel.", {
              partId: index
            });
          }
          const compression = part.compression;
          const compressionHandler = getWriteCompressionHandler(compression);
          if (!compressionHandler) {
            throw unsupportedCompressionError(compression);
          }
          const linesPerBlock = compressionHandler.linesPerBlock;
          const dataWindow = ensureWindow(part.dataWindow, "dataWindow", index);
          const displayWindow = ensureWindow(part.displayWindow ?? dataWindow, "displayWindow", index);
          const channels = part.channels.map((channel) => normalizeChannel(channel, index, dataWindow));
          const height = dataWindow.yMax - dataWindow.yMin + 1;
          const chunkCount = Math.ceil(height / linesPerBlock);
          const includeNameAttribute = isMultipart || typeof part.name === "string";
          const includeTypeAttribute = isMultipart || typeof part.type === "string";
          const attributes = normalizeAttributes(part.attributes, index);
          return {
            id: index,
            compression,
            dataWindow,
            displayWindow,
            name: part.name ?? `part_${index}`,
            type: part.type ?? "scanlineimage",
            channels,
            linesPerBlock,
            chunkCount,
            includeNameAttribute,
            includeTypeAttribute,
            attributes
          };
        });
      }
      function normalizeAttributes(attributes, partId) {
        if (attributes === void 0) return [];
        if (!attributes || typeof attributes !== "object" || Array.isArray(attributes)) {
          throw new ExrError("INVALID_WRITE_INPUT", "Part attributes must be an object.", { partId });
        }
        return Object.entries(attributes).map(([name, attribute]) => {
          if (!name || name.includes("\0")) {
            throw new ExrError("INVALID_WRITE_INPUT", "Attribute names must be non-empty C strings.", {
              partId,
              attribute: name
            });
          }
          if (RESERVED_ATTRIBUTE_NAMES.has(name)) {
            throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name} is managed by the EXR writer.`, {
              partId,
              attribute: name
            });
          }
          validateAttribute(name, attribute, partId);
          return [name, attribute];
        });
      }
      function validateFiniteAttributeNumber(name, value, partId, field = "value") {
        if (!Number.isFinite(value)) {
          throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name}.${field} must be finite.`, {
            partId,
            attribute: name,
            field
          });
        }
      }
      function validateAttribute(name, attribute, partId) {
        if (!attribute || typeof attribute !== "object") {
          throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name} is invalid.`, {
            partId,
            attribute: name
          });
        }
        if (attribute.type === "string") {
          if (typeof attribute.value !== "string") {
            throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name}.value must be a string.`, {
              partId,
              attribute: name
            });
          }
          return;
        }
        if (attribute.type === "int") {
          validateFiniteAttributeNumber(name, attribute.value, partId);
          if (!Number.isInteger(attribute.value) || attribute.value < -2147483648 || attribute.value > 2147483647) {
            throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name}.value must be an int32.`, {
              partId,
              attribute: name
            });
          }
          return;
        }
        if (attribute.type === "float") {
          validateFiniteAttributeNumber(name, attribute.value, partId);
          return;
        }
        if (attribute.type === "chromaticities") {
          if (!attribute.value || typeof attribute.value !== "object") {
            throw new ExrError(
              "INVALID_WRITE_INPUT",
              `Attribute ${name}.value must contain chromaticities.`,
              { partId, attribute: name }
            );
          }
          for (const field of CHROMATICITY_FIELDS) {
            validateFiniteAttributeNumber(name, attribute.value[field], partId, field);
          }
          return;
        }
        throw new ExrError("INVALID_WRITE_INPUT", `Attribute ${name} has an unsupported type.`, {
          partId,
          attribute: name
        });
      }
      function writeAttribute(writer, name, type, payload) {
        writer.writeCString(name);
        writer.writeCString(type);
        writer.writeInt32(payload.byteLength);
        writer.writeBytes(payload);
      }
      function writeInt32Payload(values) {
        const out = new Uint8Array(values.length * 4);
        const view = new DataView(out.buffer);
        for (let i = 0; i < values.length; i++) {
          view.setInt32(i * 4, values[i], true);
        }
        return out;
      }
      function writeFloat32Payload(values) {
        const out = new Uint8Array(values.length * 4);
        const view = new DataView(out.buffer);
        for (let i = 0; i < values.length; i++) {
          view.setFloat32(i * 4, values[i], true);
        }
        return out;
      }
      function writeCompressionPayload(compression) {
        return Uint8Array.of(compression & 255);
      }
      function writeStringPayload(value) {
        return UTF8_ENCODER.encode(value);
      }
      function writeCustomAttribute(writer, name, attribute) {
        if (attribute.type === "string") {
          writeAttribute(writer, name, attribute.type, writeStringPayload(attribute.value));
          return;
        }
        if (attribute.type === "int") {
          writeAttribute(writer, name, attribute.type, writeInt32Payload([attribute.value]));
          return;
        }
        if (attribute.type === "float") {
          writeAttribute(writer, name, attribute.type, writeFloat32Payload([attribute.value]));
          return;
        }
        const value = attribute.value;
        writeAttribute(
          writer,
          name,
          attribute.type,
          writeFloat32Payload([
            value.redX,
            value.redY,
            value.greenX,
            value.greenY,
            value.blueX,
            value.blueY,
            value.whiteX,
            value.whiteY
          ])
        );
      }
      function writeChannelsPayload(channels) {
        const writer = new ByteWriter();
        for (const channel of channels) {
          writer.writeCString(channel.name);
          writer.writeInt32(channel.pixelType);
          writer.writeUint8(channel.pLinear);
          writer.writeUint8(0);
          writer.writeUint8(0);
          writer.writeUint8(0);
          writer.writeInt32(channel.xSampling);
          writer.writeInt32(channel.ySampling);
        }
        writer.writeUint8(0);
        return writer.toUint8Array();
      }
      function writePartHeader(writer, part) {
        writeAttribute(writer, "channels", "chlist", writeChannelsPayload(part.channels));
        writeAttribute(writer, "compression", "compression", writeCompressionPayload(part.compression));
        writeAttribute(
          writer,
          "dataWindow",
          "box2i",
          writeInt32Payload([
            part.dataWindow.xMin,
            part.dataWindow.yMin,
            part.dataWindow.xMax,
            part.dataWindow.yMax
          ])
        );
        writeAttribute(
          writer,
          "displayWindow",
          "box2i",
          writeInt32Payload([
            part.displayWindow.xMin,
            part.displayWindow.yMin,
            part.displayWindow.xMax,
            part.displayWindow.yMax
          ])
        );
        writeAttribute(writer, "lineOrder", "lineOrder", Uint8Array.of(0));
        if (part.includeNameAttribute) {
          writeAttribute(writer, "name", "string", writeStringPayload(part.name));
        }
        if (part.includeTypeAttribute) {
          writeAttribute(writer, "type", "string", writeStringPayload(part.type));
        }
        for (const [name, attribute] of part.attributes) {
          writeCustomAttribute(writer, name, attribute);
        }
        writer.writeUint8(0);
      }
      function getRawChunkSize(part, chunkY, linesInChunk) {
        let expected = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          for (const channel of part.channels) {
            if (!isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            expected += channel.rowByteLength;
          }
        }
        return expected;
      }
      function clamp01(value) {
        if (!Number.isFinite(value)) return 0;
        if (value < 0) return 0;
        if (value > 1) return 1;
        return value;
      }
      function buildRawChunk(part, chunkY) {
        const linesInChunk = Math.max(0, Math.min(part.linesPerBlock, part.dataWindow.yMax - chunkY + 1));
        const raw = new Uint8Array(getRawChunkSize(part, chunkY, linesInChunk));
        const view = new DataView(raw.buffer);
        let ptr = 0;
        for (let dy = 0; dy < linesInChunk; dy++) {
          const y = chunkY + dy;
          for (const channel of part.channels) {
            if (!isSampledCoordinate5(y, channel.sampleOriginY, channel.ySampling)) {
              continue;
            }
            const sampledRow = Math.floor((y - channel.sampleOriginY) / channel.ySampling);
            const rowOffset = sampledRow * channel.sampledWidth;
            for (let x = 0; x < channel.sampledWidth; x++) {
              const value = channel.data[rowOffset + x];
              if (channel.pixelType === 1) {
                view.setUint16(ptr, float32ToFloat16(value), true);
                ptr += 2;
                continue;
              }
              if (channel.pixelType === 2) {
                view.setFloat32(ptr, value, true);
                ptr += 4;
                continue;
              }
              const quantized = Math.round(clamp01(value) * UINT32_MAX2) >>> 0;
              view.setUint32(ptr, quantized, true);
              ptr += 4;
            }
          }
        }
        return raw;
      }
      function encodeChunk(raw, part, chunkY, chunkIndex) {
        const compressionHandler = getWriteCompressionHandler(part.compression);
        if (!compressionHandler) {
          throw unsupportedCompressionError(part.compression);
        }
        try {
          return compressionHandler.encodeChunk(raw, part, chunkY);
        } catch {
          throw new ExrError("ENCODING_FAILED", "Failed to compress EXR chunk payload.", {
            partId: part.id,
            chunkIndex,
            compression: part.compression
          });
        }
      }
      function writeExr(input, options = {}) {
        const onEvent = options.onEvent;
        const t0 = nowMs3();
        const parts = normalizeParts(input);
        const isMultipart = parts.length > 1;
        emit3(onEvent, {
          phase: "encode",
          level: "info",
          code: "encode.setup",
          message: "Writer setup complete.",
          metrics: {
            parts: parts.length,
            multipart: isMultipart ? 1 : 0
          }
        });
        const writer = new ByteWriter();
        writer.writeUint32(EXR_MAGIC);
        const versionField = EXR_VERSION | (isMultipart ? EXR_MULTIPART_FLAG : 0) << 8;
        writer.writeUint32(versionField);
        for (const part of parts) {
          writePartHeader(writer, part);
        }
        if (isMultipart) {
          writer.writeUint8(0);
        }
        const offsetSlots = parts.map((part) => {
          const offsets = [];
          for (let chunk = 0; chunk < part.chunkCount; chunk++) {
            offsets.push(writer.length);
            writer.writeUint32(0);
            writer.writeUint32(0);
          }
          return offsets;
        });
        for (const part of parts) {
          const tPart = nowMs3();
          for (let chunkIndex = 0; chunkIndex < part.chunkCount; chunkIndex++) {
            const chunkOffset = writer.length;
            writer.patchUint64LE(offsetSlots[part.id][chunkIndex], chunkOffset);
            const chunkY = part.dataWindow.yMin + chunkIndex * part.linesPerBlock;
            const raw = buildRawChunk(part, chunkY);
            const encoded = encodeChunk(raw, part, chunkY, chunkIndex);
            if (isMultipart) {
              writer.writeInt32(part.id);
            }
            writer.writeInt32(chunkY);
            writer.writeInt32(encoded.byteLength);
            writer.writeBytes(encoded);
          }
          emit3(onEvent, {
            phase: "encode",
            level: "info",
            code: "encode.part.complete",
            message: `Encoded part ${part.id}.`,
            metrics: {
              partId: part.id,
              chunks: part.chunkCount,
              compression: part.compression,
              ms: (nowMs3() - tPart).toFixed(3)
            }
          });
        }
        const out = writer.toUint8Array();
        emit3(onEvent, {
          phase: "encode",
          level: "info",
          code: "encode.complete",
          message: "EXR encode complete.",
          metrics: {
            parts: parts.length,
            bytes: out.byteLength,
            totalMs: (nowMs3() - t0).toFixed(3)
          }
        });
        return out;
      }
    }
  });

  // work/native-build/node_modules/.pnpm/fflate@0.8.2/node_modules/fflate/lib/browser.cjs
  var require_browser2 = __commonJS({
    "work/native-build/node_modules/.pnpm/fflate@0.8.2/node_modules/fflate/lib/browser.cjs"(exports) {
      "use strict";
      var ch2 = {};
      var node_worker_1 = {};
      node_worker_1["default"] = (function(c, id, msg, transfer, cb) {
        var w = new Worker(ch2[id] || (ch2[id] = URL.createObjectURL(new Blob([
          c + ';addEventListener("error",function(e){e=e.error;postMessage({$e$:[e.message,e.code,e.stack]})})'
        ], { type: "text/javascript" }))));
        w.onmessage = function(e) {
          var d = e.data, ed = d.$e$;
          if (ed) {
            var err2 = new Error(ed[0]);
            err2["code"] = ed[1];
            err2.stack = ed[2];
            cb(err2, null);
          } else
            cb(null, d);
        };
        w.postMessage(msg, transfer);
        return w;
      });
      var u8 = Uint8Array;
      var u16 = Uint16Array;
      var i32 = Int32Array;
      var fleb = new u8([
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        1,
        1,
        1,
        1,
        2,
        2,
        2,
        2,
        3,
        3,
        3,
        3,
        4,
        4,
        4,
        4,
        5,
        5,
        5,
        5,
        0,
        /* unused */
        0,
        0,
        /* impossible */
        0
      ]);
      var fdeb = new u8([
        0,
        0,
        0,
        0,
        1,
        1,
        2,
        2,
        3,
        3,
        4,
        4,
        5,
        5,
        6,
        6,
        7,
        7,
        8,
        8,
        9,
        9,
        10,
        10,
        11,
        11,
        12,
        12,
        13,
        13,
        /* unused */
        0,
        0
      ]);
      var clim = new u8([16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]);
      var freb = function(eb, start) {
        var b = new u16(31);
        for (var i2 = 0; i2 < 31; ++i2) {
          b[i2] = start += 1 << eb[i2 - 1];
        }
        var r = new i32(b[30]);
        for (var i2 = 1; i2 < 30; ++i2) {
          for (var j = b[i2]; j < b[i2 + 1]; ++j) {
            r[j] = j - b[i2] << 5 | i2;
          }
        }
        return { b, r };
      };
      var _a = freb(fleb, 2);
      var fl = _a.b;
      var revfl = _a.r;
      fl[28] = 258, revfl[258] = 28;
      var _b = freb(fdeb, 0);
      var fd = _b.b;
      var revfd = _b.r;
      var rev = new u16(32768);
      for (i = 0; i < 32768; ++i) {
        x = (i & 43690) >> 1 | (i & 21845) << 1;
        x = (x & 52428) >> 2 | (x & 13107) << 2;
        x = (x & 61680) >> 4 | (x & 3855) << 4;
        rev[i] = ((x & 65280) >> 8 | (x & 255) << 8) >> 1;
      }
      var x;
      var i;
      var hMap = (function(cd, mb, r) {
        var s = cd.length;
        var i2 = 0;
        var l = new u16(mb);
        for (; i2 < s; ++i2) {
          if (cd[i2])
            ++l[cd[i2] - 1];
        }
        var le = new u16(mb);
        for (i2 = 1; i2 < mb; ++i2) {
          le[i2] = le[i2 - 1] + l[i2 - 1] << 1;
        }
        var co;
        if (r) {
          co = new u16(1 << mb);
          var rvb = 15 - mb;
          for (i2 = 0; i2 < s; ++i2) {
            if (cd[i2]) {
              var sv = i2 << 4 | cd[i2];
              var r_1 = mb - cd[i2];
              var v = le[cd[i2] - 1]++ << r_1;
              for (var m = v | (1 << r_1) - 1; v <= m; ++v) {
                co[rev[v] >> rvb] = sv;
              }
            }
          }
        } else {
          co = new u16(s);
          for (i2 = 0; i2 < s; ++i2) {
            if (cd[i2]) {
              co[i2] = rev[le[cd[i2] - 1]++] >> 15 - cd[i2];
            }
          }
        }
        return co;
      });
      var flt = new u8(288);
      for (i = 0; i < 144; ++i)
        flt[i] = 8;
      var i;
      for (i = 144; i < 256; ++i)
        flt[i] = 9;
      var i;
      for (i = 256; i < 280; ++i)
        flt[i] = 7;
      var i;
      for (i = 280; i < 288; ++i)
        flt[i] = 8;
      var i;
      var fdt = new u8(32);
      for (i = 0; i < 32; ++i)
        fdt[i] = 5;
      var i;
      var flm = /* @__PURE__ */ hMap(flt, 9, 0);
      var flrm = /* @__PURE__ */ hMap(flt, 9, 1);
      var fdm = /* @__PURE__ */ hMap(fdt, 5, 0);
      var fdrm = /* @__PURE__ */ hMap(fdt, 5, 1);
      var max = function(a) {
        var m = a[0];
        for (var i2 = 1; i2 < a.length; ++i2) {
          if (a[i2] > m)
            m = a[i2];
        }
        return m;
      };
      var bits = function(d, p, m) {
        var o = p / 8 | 0;
        return (d[o] | d[o + 1] << 8) >> (p & 7) & m;
      };
      var bits16 = function(d, p) {
        var o = p / 8 | 0;
        return (d[o] | d[o + 1] << 8 | d[o + 2] << 16) >> (p & 7);
      };
      var shft = function(p) {
        return (p + 7) / 8 | 0;
      };
      var slc = function(v, s, e) {
        if (s == null || s < 0)
          s = 0;
        if (e == null || e > v.length)
          e = v.length;
        return new u8(v.subarray(s, e));
      };
      exports.FlateErrorCode = {
        UnexpectedEOF: 0,
        InvalidBlockType: 1,
        InvalidLengthLiteral: 2,
        InvalidDistance: 3,
        StreamFinished: 4,
        NoStreamHandler: 5,
        InvalidHeader: 6,
        NoCallback: 7,
        InvalidUTF8: 8,
        ExtraFieldTooLong: 9,
        InvalidDate: 10,
        FilenameTooLong: 11,
        StreamFinishing: 12,
        InvalidZipData: 13,
        UnknownCompressionMethod: 14
      };
      var ec = [
        "unexpected EOF",
        "invalid block type",
        "invalid length/literal",
        "invalid distance",
        "stream finished",
        "no stream handler",
        ,
        "no callback",
        "invalid UTF-8 data",
        "extra field too long",
        "date not in range 1980-2099",
        "filename too long",
        "stream finishing",
        "invalid zip data"
        // determined by unknown compression method
      ];
      var err = function(ind, msg, nt) {
        var e = new Error(msg || ec[ind]);
        e.code = ind;
        if (Error.captureStackTrace)
          Error.captureStackTrace(e, err);
        if (!nt)
          throw e;
        return e;
      };
      var inflt = function(dat, st, buf, dict) {
        var sl = dat.length, dl = dict ? dict.length : 0;
        if (!sl || st.f && !st.l)
          return buf || new u8(0);
        var noBuf = !buf;
        var resize = noBuf || st.i != 2;
        var noSt = st.i;
        if (noBuf)
          buf = new u8(sl * 3);
        var cbuf = function(l2) {
          var bl = buf.length;
          if (l2 > bl) {
            var nbuf = new u8(Math.max(bl * 2, l2));
            nbuf.set(buf);
            buf = nbuf;
          }
        };
        var final = st.f || 0, pos = st.p || 0, bt = st.b || 0, lm = st.l, dm = st.d, lbt = st.m, dbt = st.n;
        var tbts = sl * 8;
        do {
          if (!lm) {
            final = bits(dat, pos, 1);
            var type = bits(dat, pos + 1, 3);
            pos += 3;
            if (!type) {
              var s = shft(pos) + 4, l = dat[s - 4] | dat[s - 3] << 8, t = s + l;
              if (t > sl) {
                if (noSt)
                  err(0);
                break;
              }
              if (resize)
                cbuf(bt + l);
              buf.set(dat.subarray(s, t), bt);
              st.b = bt += l, st.p = pos = t * 8, st.f = final;
              continue;
            } else if (type == 1)
              lm = flrm, dm = fdrm, lbt = 9, dbt = 5;
            else if (type == 2) {
              var hLit = bits(dat, pos, 31) + 257, hcLen = bits(dat, pos + 10, 15) + 4;
              var tl = hLit + bits(dat, pos + 5, 31) + 1;
              pos += 14;
              var ldt = new u8(tl);
              var clt = new u8(19);
              for (var i2 = 0; i2 < hcLen; ++i2) {
                clt[clim[i2]] = bits(dat, pos + i2 * 3, 7);
              }
              pos += hcLen * 3;
              var clb = max(clt), clbmsk = (1 << clb) - 1;
              var clm = hMap(clt, clb, 1);
              for (var i2 = 0; i2 < tl; ) {
                var r = clm[bits(dat, pos, clbmsk)];
                pos += r & 15;
                var s = r >> 4;
                if (s < 16) {
                  ldt[i2++] = s;
                } else {
                  var c = 0, n = 0;
                  if (s == 16)
                    n = 3 + bits(dat, pos, 3), pos += 2, c = ldt[i2 - 1];
                  else if (s == 17)
                    n = 3 + bits(dat, pos, 7), pos += 3;
                  else if (s == 18)
                    n = 11 + bits(dat, pos, 127), pos += 7;
                  while (n--)
                    ldt[i2++] = c;
                }
              }
              var lt = ldt.subarray(0, hLit), dt = ldt.subarray(hLit);
              lbt = max(lt);
              dbt = max(dt);
              lm = hMap(lt, lbt, 1);
              dm = hMap(dt, dbt, 1);
            } else
              err(1);
            if (pos > tbts) {
              if (noSt)
                err(0);
              break;
            }
          }
          if (resize)
            cbuf(bt + 131072);
          var lms = (1 << lbt) - 1, dms = (1 << dbt) - 1;
          var lpos = pos;
          for (; ; lpos = pos) {
            var c = lm[bits16(dat, pos) & lms], sym = c >> 4;
            pos += c & 15;
            if (pos > tbts) {
              if (noSt)
                err(0);
              break;
            }
            if (!c)
              err(2);
            if (sym < 256)
              buf[bt++] = sym;
            else if (sym == 256) {
              lpos = pos, lm = null;
              break;
            } else {
              var add = sym - 254;
              if (sym > 264) {
                var i2 = sym - 257, b = fleb[i2];
                add = bits(dat, pos, (1 << b) - 1) + fl[i2];
                pos += b;
              }
              var d = dm[bits16(dat, pos) & dms], dsym = d >> 4;
              if (!d)
                err(3);
              pos += d & 15;
              var dt = fd[dsym];
              if (dsym > 3) {
                var b = fdeb[dsym];
                dt += bits16(dat, pos) & (1 << b) - 1, pos += b;
              }
              if (pos > tbts) {
                if (noSt)
                  err(0);
                break;
              }
              if (resize)
                cbuf(bt + 131072);
              var end = bt + add;
              if (bt < dt) {
                var shift = dl - dt, dend = Math.min(dt, end);
                if (shift + bt < 0)
                  err(3);
                for (; bt < dend; ++bt)
                  buf[bt] = dict[shift + bt];
              }
              for (; bt < end; ++bt)
                buf[bt] = buf[bt - dt];
            }
          }
          st.l = lm, st.p = lpos, st.b = bt, st.f = final;
          if (lm)
            final = 1, st.m = lbt, st.d = dm, st.n = dbt;
        } while (!final);
        return bt != buf.length && noBuf ? slc(buf, 0, bt) : buf.subarray(0, bt);
      };
      var wbits = function(d, p, v) {
        v <<= p & 7;
        var o = p / 8 | 0;
        d[o] |= v;
        d[o + 1] |= v >> 8;
      };
      var wbits16 = function(d, p, v) {
        v <<= p & 7;
        var o = p / 8 | 0;
        d[o] |= v;
        d[o + 1] |= v >> 8;
        d[o + 2] |= v >> 16;
      };
      var hTree = function(d, mb) {
        var t = [];
        for (var i2 = 0; i2 < d.length; ++i2) {
          if (d[i2])
            t.push({ s: i2, f: d[i2] });
        }
        var s = t.length;
        var t2 = t.slice();
        if (!s)
          return { t: et, l: 0 };
        if (s == 1) {
          var v = new u8(t[0].s + 1);
          v[t[0].s] = 1;
          return { t: v, l: 1 };
        }
        t.sort(function(a, b) {
          return a.f - b.f;
        });
        t.push({ s: -1, f: 25001 });
        var l = t[0], r = t[1], i0 = 0, i1 = 1, i22 = 2;
        t[0] = { s: -1, f: l.f + r.f, l, r };
        while (i1 != s - 1) {
          l = t[t[i0].f < t[i22].f ? i0++ : i22++];
          r = t[i0 != i1 && t[i0].f < t[i22].f ? i0++ : i22++];
          t[i1++] = { s: -1, f: l.f + r.f, l, r };
        }
        var maxSym = t2[0].s;
        for (var i2 = 1; i2 < s; ++i2) {
          if (t2[i2].s > maxSym)
            maxSym = t2[i2].s;
        }
        var tr = new u16(maxSym + 1);
        var mbt = ln(t[i1 - 1], tr, 0);
        if (mbt > mb) {
          var i2 = 0, dt = 0;
          var lft = mbt - mb, cst = 1 << lft;
          t2.sort(function(a, b) {
            return tr[b.s] - tr[a.s] || a.f - b.f;
          });
          for (; i2 < s; ++i2) {
            var i2_1 = t2[i2].s;
            if (tr[i2_1] > mb) {
              dt += cst - (1 << mbt - tr[i2_1]);
              tr[i2_1] = mb;
            } else
              break;
          }
          dt >>= lft;
          while (dt > 0) {
            var i2_2 = t2[i2].s;
            if (tr[i2_2] < mb)
              dt -= 1 << mb - tr[i2_2]++ - 1;
            else
              ++i2;
          }
          for (; i2 >= 0 && dt; --i2) {
            var i2_3 = t2[i2].s;
            if (tr[i2_3] == mb) {
              --tr[i2_3];
              ++dt;
            }
          }
          mbt = mb;
        }
        return { t: new u8(tr), l: mbt };
      };
      var ln = function(n, l, d) {
        return n.s == -1 ? Math.max(ln(n.l, l, d + 1), ln(n.r, l, d + 1)) : l[n.s] = d;
      };
      var lc = function(c) {
        var s = c.length;
        while (s && !c[--s])
          ;
        var cl = new u16(++s);
        var cli = 0, cln = c[0], cls = 1;
        var w = function(v) {
          cl[cli++] = v;
        };
        for (var i2 = 1; i2 <= s; ++i2) {
          if (c[i2] == cln && i2 != s)
            ++cls;
          else {
            if (!cln && cls > 2) {
              for (; cls > 138; cls -= 138)
                w(32754);
              if (cls > 2) {
                w(cls > 10 ? cls - 11 << 5 | 28690 : cls - 3 << 5 | 12305);
                cls = 0;
              }
            } else if (cls > 3) {
              w(cln), --cls;
              for (; cls > 6; cls -= 6)
                w(8304);
              if (cls > 2)
                w(cls - 3 << 5 | 8208), cls = 0;
            }
            while (cls--)
              w(cln);
            cls = 1;
            cln = c[i2];
          }
        }
        return { c: cl.subarray(0, cli), n: s };
      };
      var clen = function(cf, cl) {
        var l = 0;
        for (var i2 = 0; i2 < cl.length; ++i2)
          l += cf[i2] * cl[i2];
        return l;
      };
      var wfblk = function(out, pos, dat) {
        var s = dat.length;
        var o = shft(pos + 2);
        out[o] = s & 255;
        out[o + 1] = s >> 8;
        out[o + 2] = out[o] ^ 255;
        out[o + 3] = out[o + 1] ^ 255;
        for (var i2 = 0; i2 < s; ++i2)
          out[o + i2 + 4] = dat[i2];
        return (o + 4 + s) * 8;
      };
      var wblk = function(dat, out, final, syms, lf, df, eb, li, bs, bl, p) {
        wbits(out, p++, final);
        ++lf[256];
        var _a2 = hTree(lf, 15), dlt = _a2.t, mlb = _a2.l;
        var _b2 = hTree(df, 15), ddt = _b2.t, mdb = _b2.l;
        var _c = lc(dlt), lclt = _c.c, nlc = _c.n;
        var _d = lc(ddt), lcdt = _d.c, ndc = _d.n;
        var lcfreq = new u16(19);
        for (var i2 = 0; i2 < lclt.length; ++i2)
          ++lcfreq[lclt[i2] & 31];
        for (var i2 = 0; i2 < lcdt.length; ++i2)
          ++lcfreq[lcdt[i2] & 31];
        var _e = hTree(lcfreq, 7), lct = _e.t, mlcb = _e.l;
        var nlcc = 19;
        for (; nlcc > 4 && !lct[clim[nlcc - 1]]; --nlcc)
          ;
        var flen = bl + 5 << 3;
        var ftlen = clen(lf, flt) + clen(df, fdt) + eb;
        var dtlen = clen(lf, dlt) + clen(df, ddt) + eb + 14 + 3 * nlcc + clen(lcfreq, lct) + 2 * lcfreq[16] + 3 * lcfreq[17] + 7 * lcfreq[18];
        if (bs >= 0 && flen <= ftlen && flen <= dtlen)
          return wfblk(out, p, dat.subarray(bs, bs + bl));
        var lm, ll, dm, dl;
        wbits(out, p, 1 + (dtlen < ftlen)), p += 2;
        if (dtlen < ftlen) {
          lm = hMap(dlt, mlb, 0), ll = dlt, dm = hMap(ddt, mdb, 0), dl = ddt;
          var llm = hMap(lct, mlcb, 0);
          wbits(out, p, nlc - 257);
          wbits(out, p + 5, ndc - 1);
          wbits(out, p + 10, nlcc - 4);
          p += 14;
          for (var i2 = 0; i2 < nlcc; ++i2)
            wbits(out, p + 3 * i2, lct[clim[i2]]);
          p += 3 * nlcc;
          var lcts = [lclt, lcdt];
          for (var it = 0; it < 2; ++it) {
            var clct = lcts[it];
            for (var i2 = 0; i2 < clct.length; ++i2) {
              var len = clct[i2] & 31;
              wbits(out, p, llm[len]), p += lct[len];
              if (len > 15)
                wbits(out, p, clct[i2] >> 5 & 127), p += clct[i2] >> 12;
            }
          }
        } else {
          lm = flm, ll = flt, dm = fdm, dl = fdt;
        }
        for (var i2 = 0; i2 < li; ++i2) {
          var sym = syms[i2];
          if (sym > 255) {
            var len = sym >> 18 & 31;
            wbits16(out, p, lm[len + 257]), p += ll[len + 257];
            if (len > 7)
              wbits(out, p, sym >> 23 & 31), p += fleb[len];
            var dst = sym & 31;
            wbits16(out, p, dm[dst]), p += dl[dst];
            if (dst > 3)
              wbits16(out, p, sym >> 5 & 8191), p += fdeb[dst];
          } else {
            wbits16(out, p, lm[sym]), p += ll[sym];
          }
        }
        wbits16(out, p, lm[256]);
        return p + ll[256];
      };
      var deo = /* @__PURE__ */ new i32([65540, 131080, 131088, 131104, 262176, 1048704, 1048832, 2114560, 2117632]);
      var et = /* @__PURE__ */ new u8(0);
      var dflt = function(dat, lvl, plvl, pre, post, st) {
        var s = st.z || dat.length;
        var o = new u8(pre + s + 5 * (1 + Math.ceil(s / 7e3)) + post);
        var w = o.subarray(pre, o.length - post);
        var lst = st.l;
        var pos = (st.r || 0) & 7;
        if (lvl) {
          if (pos)
            w[0] = st.r >> 3;
          var opt = deo[lvl - 1];
          var n = opt >> 13, c = opt & 8191;
          var msk_1 = (1 << plvl) - 1;
          var prev = st.p || new u16(32768), head = st.h || new u16(msk_1 + 1);
          var bs1_1 = Math.ceil(plvl / 3), bs2_1 = 2 * bs1_1;
          var hsh = function(i3) {
            return (dat[i3] ^ dat[i3 + 1] << bs1_1 ^ dat[i3 + 2] << bs2_1) & msk_1;
          };
          var syms = new i32(25e3);
          var lf = new u16(288), df = new u16(32);
          var lc_1 = 0, eb = 0, i2 = st.i || 0, li = 0, wi = st.w || 0, bs = 0;
          for (; i2 + 2 < s; ++i2) {
            var hv = hsh(i2);
            var imod = i2 & 32767, pimod = head[hv];
            prev[imod] = pimod;
            head[hv] = imod;
            if (wi <= i2) {
              var rem = s - i2;
              if ((lc_1 > 7e3 || li > 24576) && (rem > 423 || !lst)) {
                pos = wblk(dat, w, 0, syms, lf, df, eb, li, bs, i2 - bs, pos);
                li = lc_1 = eb = 0, bs = i2;
                for (var j = 0; j < 286; ++j)
                  lf[j] = 0;
                for (var j = 0; j < 30; ++j)
                  df[j] = 0;
              }
              var l = 2, d = 0, ch_1 = c, dif = imod - pimod & 32767;
              if (rem > 2 && hv == hsh(i2 - dif)) {
                var maxn = Math.min(n, rem) - 1;
                var maxd = Math.min(32767, i2);
                var ml = Math.min(258, rem);
                while (dif <= maxd && --ch_1 && imod != pimod) {
                  if (dat[i2 + l] == dat[i2 + l - dif]) {
                    var nl = 0;
                    for (; nl < ml && dat[i2 + nl] == dat[i2 + nl - dif]; ++nl)
                      ;
                    if (nl > l) {
                      l = nl, d = dif;
                      if (nl > maxn)
                        break;
                      var mmd = Math.min(dif, nl - 2);
                      var md = 0;
                      for (var j = 0; j < mmd; ++j) {
                        var ti = i2 - dif + j & 32767;
                        var pti = prev[ti];
                        var cd = ti - pti & 32767;
                        if (cd > md)
                          md = cd, pimod = ti;
                      }
                    }
                  }
                  imod = pimod, pimod = prev[imod];
                  dif += imod - pimod & 32767;
                }
              }
              if (d) {
                syms[li++] = 268435456 | revfl[l] << 18 | revfd[d];
                var lin = revfl[l] & 31, din = revfd[d] & 31;
                eb += fleb[lin] + fdeb[din];
                ++lf[257 + lin];
                ++df[din];
                wi = i2 + l;
                ++lc_1;
              } else {
                syms[li++] = dat[i2];
                ++lf[dat[i2]];
              }
            }
          }
          for (i2 = Math.max(i2, wi); i2 < s; ++i2) {
            syms[li++] = dat[i2];
            ++lf[dat[i2]];
          }
          pos = wblk(dat, w, lst, syms, lf, df, eb, li, bs, i2 - bs, pos);
          if (!lst) {
            st.r = pos & 7 | w[pos / 8 | 0] << 3;
            pos -= 7;
            st.h = head, st.p = prev, st.i = i2, st.w = wi;
          }
        } else {
          for (var i2 = st.w || 0; i2 < s + lst; i2 += 65535) {
            var e = i2 + 65535;
            if (e >= s) {
              w[pos / 8 | 0] = lst;
              e = s;
            }
            pos = wfblk(w, pos + 1, dat.subarray(i2, e));
          }
          st.i = s;
        }
        return slc(o, 0, pre + shft(pos) + post);
      };
      var crct = /* @__PURE__ */ (function() {
        var t = new Int32Array(256);
        for (var i2 = 0; i2 < 256; ++i2) {
          var c = i2, k = 9;
          while (--k)
            c = (c & 1 && -306674912) ^ c >>> 1;
          t[i2] = c;
        }
        return t;
      })();
      var crc = function() {
        var c = -1;
        return {
          p: function(d) {
            var cr = c;
            for (var i2 = 0; i2 < d.length; ++i2)
              cr = crct[cr & 255 ^ d[i2]] ^ cr >>> 8;
            c = cr;
          },
          d: function() {
            return ~c;
          }
        };
      };
      var adler = function() {
        var a = 1, b = 0;
        return {
          p: function(d) {
            var n = a, m = b;
            var l = d.length | 0;
            for (var i2 = 0; i2 != l; ) {
              var e = Math.min(i2 + 2655, l);
              for (; i2 < e; ++i2)
                m += n += d[i2];
              n = (n & 65535) + 15 * (n >> 16), m = (m & 65535) + 15 * (m >> 16);
            }
            a = n, b = m;
          },
          d: function() {
            a %= 65521, b %= 65521;
            return (a & 255) << 24 | (a & 65280) << 8 | (b & 255) << 8 | b >> 8;
          }
        };
      };
      var dopt = function(dat, opt, pre, post, st) {
        if (!st) {
          st = { l: 1 };
          if (opt.dictionary) {
            var dict = opt.dictionary.subarray(-32768);
            var newDat = new u8(dict.length + dat.length);
            newDat.set(dict);
            newDat.set(dat, dict.length);
            dat = newDat;
            st.w = dict.length;
          }
        }
        return dflt(dat, opt.level == null ? 6 : opt.level, opt.mem == null ? st.l ? Math.ceil(Math.max(8, Math.min(13, Math.log(dat.length))) * 1.5) : 20 : 12 + opt.mem, pre, post, st);
      };
      var mrg = function(a, b) {
        var o = {};
        for (var k in a)
          o[k] = a[k];
        for (var k in b)
          o[k] = b[k];
        return o;
      };
      var wcln = function(fn, fnStr, td2) {
        var dt = fn();
        var st = fn.toString();
        var ks = st.slice(st.indexOf("[") + 1, st.lastIndexOf("]")).replace(/\s+/g, "").split(",");
        for (var i2 = 0; i2 < dt.length; ++i2) {
          var v = dt[i2], k = ks[i2];
          if (typeof v == "function") {
            fnStr += ";" + k + "=";
            var st_1 = v.toString();
            if (v.prototype) {
              if (st_1.indexOf("[native code]") != -1) {
                var spInd = st_1.indexOf(" ", 8) + 1;
                fnStr += st_1.slice(spInd, st_1.indexOf("(", spInd));
              } else {
                fnStr += st_1;
                for (var t in v.prototype)
                  fnStr += ";" + k + ".prototype." + t + "=" + v.prototype[t].toString();
              }
            } else
              fnStr += st_1;
          } else
            td2[k] = v;
        }
        return fnStr;
      };
      var ch = [];
      var cbfs = function(v) {
        var tl = [];
        for (var k in v) {
          if (v[k].buffer) {
            tl.push((v[k] = new v[k].constructor(v[k])).buffer);
          }
        }
        return tl;
      };
      var wrkr = function(fns, init, id, cb) {
        if (!ch[id]) {
          var fnStr = "", td_1 = {}, m = fns.length - 1;
          for (var i2 = 0; i2 < m; ++i2)
            fnStr = wcln(fns[i2], fnStr, td_1);
          ch[id] = { c: wcln(fns[m], fnStr, td_1), e: td_1 };
        }
        var td2 = mrg({}, ch[id].e);
        return (0, node_worker_1.default)(ch[id].c + ";onmessage=function(e){for(var k in e.data)self[k]=e.data[k];onmessage=" + init.toString() + "}", id, td2, cbfs(td2), cb);
      };
      var bInflt = function() {
        return [u8, u16, i32, fleb, fdeb, clim, fl, fd, flrm, fdrm, rev, ec, hMap, max, bits, bits16, shft, slc, err, inflt, inflateSync, pbf, gopt];
      };
      var bDflt = function() {
        return [u8, u16, i32, fleb, fdeb, clim, revfl, revfd, flm, flt, fdm, fdt, rev, deo, et, hMap, wbits, wbits16, hTree, ln, lc, clen, wfblk, wblk, shft, slc, dflt, dopt, deflateSync, pbf];
      };
      var gze = function() {
        return [gzh, gzhl, wbytes, crc, crct];
      };
      var guze = function() {
        return [gzs, gzl];
      };
      var zle = function() {
        return [zlh, wbytes, adler];
      };
      var zule = function() {
        return [zls];
      };
      var pbf = function(msg) {
        return postMessage(msg, [msg.buffer]);
      };
      var gopt = function(o) {
        return o && {
          out: o.size && new u8(o.size),
          dictionary: o.dictionary
        };
      };
      var cbify = function(dat, opts, fns, init, id, cb) {
        var w = wrkr(fns, init, id, function(err2, dat2) {
          w.terminate();
          cb(err2, dat2);
        });
        w.postMessage([dat, opts], opts.consume ? [dat.buffer] : []);
        return function() {
          w.terminate();
        };
      };
      var astrm = function(strm) {
        strm.ondata = function(dat, final) {
          return postMessage([dat, final], [dat.buffer]);
        };
        return function(ev) {
          if (ev.data.length) {
            strm.push(ev.data[0], ev.data[1]);
            postMessage([ev.data[0].length]);
          } else
            strm.flush();
        };
      };
      var astrmify = function(fns, strm, opts, init, id, flush, ext) {
        var t;
        var w = wrkr(fns, init, id, function(err2, dat) {
          if (err2)
            w.terminate(), strm.ondata.call(strm, err2);
          else if (!Array.isArray(dat))
            ext(dat);
          else if (dat.length == 1) {
            strm.queuedSize -= dat[0];
            if (strm.ondrain)
              strm.ondrain(dat[0]);
          } else {
            if (dat[1])
              w.terminate();
            strm.ondata.call(strm, err2, dat[0], dat[1]);
          }
        });
        w.postMessage(opts);
        strm.queuedSize = 0;
        strm.push = function(d, f) {
          if (!strm.ondata)
            err(5);
          if (t)
            strm.ondata(err(4, 0, 1), null, !!f);
          strm.queuedSize += d.length;
          w.postMessage([d, t = f], [d.buffer]);
        };
        strm.terminate = function() {
          w.terminate();
        };
        if (flush) {
          strm.flush = function() {
            w.postMessage([]);
          };
        }
      };
      var b2 = function(d, b) {
        return d[b] | d[b + 1] << 8;
      };
      var b4 = function(d, b) {
        return (d[b] | d[b + 1] << 8 | d[b + 2] << 16 | d[b + 3] << 24) >>> 0;
      };
      var b8 = function(d, b) {
        return b4(d, b) + b4(d, b + 4) * 4294967296;
      };
      var wbytes = function(d, b, v) {
        for (; v; ++b)
          d[b] = v, v >>>= 8;
      };
      var gzh = function(c, o) {
        var fn = o.filename;
        c[0] = 31, c[1] = 139, c[2] = 8, c[8] = o.level < 2 ? 4 : o.level == 9 ? 2 : 0, c[9] = 3;
        if (o.mtime != 0)
          wbytes(c, 4, Math.floor(new Date(o.mtime || Date.now()) / 1e3));
        if (fn) {
          c[3] = 8;
          for (var i2 = 0; i2 <= fn.length; ++i2)
            c[i2 + 10] = fn.charCodeAt(i2);
        }
      };
      var gzs = function(d) {
        if (d[0] != 31 || d[1] != 139 || d[2] != 8)
          err(6, "invalid gzip data");
        var flg = d[3];
        var st = 10;
        if (flg & 4)
          st += (d[10] | d[11] << 8) + 2;
        for (var zs = (flg >> 3 & 1) + (flg >> 4 & 1); zs > 0; zs -= !d[st++])
          ;
        return st + (flg & 2);
      };
      var gzl = function(d) {
        var l = d.length;
        return (d[l - 4] | d[l - 3] << 8 | d[l - 2] << 16 | d[l - 1] << 24) >>> 0;
      };
      var gzhl = function(o) {
        return 10 + (o.filename ? o.filename.length + 1 : 0);
      };
      var zlh = function(c, o) {
        var lv = o.level, fl2 = lv == 0 ? 0 : lv < 6 ? 1 : lv == 9 ? 3 : 2;
        c[0] = 120, c[1] = fl2 << 6 | (o.dictionary && 32);
        c[1] |= 31 - (c[0] << 8 | c[1]) % 31;
        if (o.dictionary) {
          var h = adler();
          h.p(o.dictionary);
          wbytes(c, 2, h.d());
        }
      };
      var zls = function(d, dict) {
        if ((d[0] & 15) != 8 || d[0] >> 4 > 7 || (d[0] << 8 | d[1]) % 31)
          err(6, "invalid zlib data");
        if ((d[1] >> 5 & 1) == +!dict)
          err(6, "invalid zlib data: " + (d[1] & 32 ? "need" : "unexpected") + " dictionary");
        return (d[1] >> 3 & 4) + 2;
      };
      function StrmOpt(opts, cb) {
        if (typeof opts == "function")
          cb = opts, opts = {};
        this.ondata = cb;
        return opts;
      }
      var Deflate = /* @__PURE__ */ (function() {
        function Deflate2(opts, cb) {
          if (typeof opts == "function")
            cb = opts, opts = {};
          this.ondata = cb;
          this.o = opts || {};
          this.s = { l: 0, i: 32768, w: 32768, z: 32768 };
          this.b = new u8(98304);
          if (this.o.dictionary) {
            var dict = this.o.dictionary.subarray(-32768);
            this.b.set(dict, 32768 - dict.length);
            this.s.i = 32768 - dict.length;
          }
        }
        Deflate2.prototype.p = function(c, f) {
          this.ondata(dopt(c, this.o, 0, 0, this.s), f);
        };
        Deflate2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (this.s.l)
            err(4);
          var endLen = chunk.length + this.s.z;
          if (endLen > this.b.length) {
            if (endLen > 2 * this.b.length - 32768) {
              var newBuf = new u8(endLen & -32768);
              newBuf.set(this.b.subarray(0, this.s.z));
              this.b = newBuf;
            }
            var split = this.b.length - this.s.z;
            this.b.set(chunk.subarray(0, split), this.s.z);
            this.s.z = this.b.length;
            this.p(this.b, false);
            this.b.set(this.b.subarray(-32768));
            this.b.set(chunk.subarray(split), 32768);
            this.s.z = chunk.length - split + 32768;
            this.s.i = 32766, this.s.w = 32768;
          } else {
            this.b.set(chunk, this.s.z);
            this.s.z += chunk.length;
          }
          this.s.l = final & 1;
          if (this.s.z > this.s.w + 8191 || final) {
            this.p(this.b, final || false);
            this.s.w = this.s.i, this.s.i -= 2;
          }
        };
        Deflate2.prototype.flush = function() {
          if (!this.ondata)
            err(5);
          if (this.s.l)
            err(4);
          this.p(this.b, false);
          this.s.w = this.s.i, this.s.i -= 2;
        };
        return Deflate2;
      })();
      exports.Deflate = Deflate;
      var AsyncDeflate = /* @__PURE__ */ (function() {
        function AsyncDeflate2(opts, cb) {
          astrmify([
            bDflt,
            function() {
              return [astrm, Deflate];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Deflate(ev.data);
            onmessage = astrm(strm);
          }, 6, 1);
        }
        return AsyncDeflate2;
      })();
      exports.AsyncDeflate = AsyncDeflate;
      function deflate(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt
        ], function(ev) {
          return pbf(deflateSync(ev.data[0], ev.data[1]));
        }, 0, cb);
      }
      exports.deflate = deflate;
      function deflateSync(data, opts) {
        return dopt(data, opts || {}, 0, 0);
      }
      exports.deflateSync = deflateSync;
      var Inflate = /* @__PURE__ */ (function() {
        function Inflate2(opts, cb) {
          if (typeof opts == "function")
            cb = opts, opts = {};
          this.ondata = cb;
          var dict = opts && opts.dictionary && opts.dictionary.subarray(-32768);
          this.s = { i: 0, b: dict ? dict.length : 0 };
          this.o = new u8(32768);
          this.p = new u8(0);
          if (dict)
            this.o.set(dict);
        }
        Inflate2.prototype.e = function(c) {
          if (!this.ondata)
            err(5);
          if (this.d)
            err(4);
          if (!this.p.length)
            this.p = c;
          else if (c.length) {
            var n = new u8(this.p.length + c.length);
            n.set(this.p), n.set(c, this.p.length), this.p = n;
          }
        };
        Inflate2.prototype.c = function(final) {
          this.s.i = +(this.d = final || false);
          var bts = this.s.b;
          var dt = inflt(this.p, this.s, this.o);
          this.ondata(slc(dt, bts, this.s.b), this.d);
          this.o = slc(dt, this.s.b - 32768), this.s.b = this.o.length;
          this.p = slc(this.p, this.s.p / 8 | 0), this.s.p &= 7;
        };
        Inflate2.prototype.push = function(chunk, final) {
          this.e(chunk), this.c(final);
        };
        return Inflate2;
      })();
      exports.Inflate = Inflate;
      var AsyncInflate = /* @__PURE__ */ (function() {
        function AsyncInflate2(opts, cb) {
          astrmify([
            bInflt,
            function() {
              return [astrm, Inflate];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Inflate(ev.data);
            onmessage = astrm(strm);
          }, 7, 0);
        }
        return AsyncInflate2;
      })();
      exports.AsyncInflate = AsyncInflate;
      function inflate(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt
        ], function(ev) {
          return pbf(inflateSync(ev.data[0], gopt(ev.data[1])));
        }, 1, cb);
      }
      exports.inflate = inflate;
      function inflateSync(data, opts) {
        return inflt(data, { i: 2 }, opts && opts.out, opts && opts.dictionary);
      }
      exports.inflateSync = inflateSync;
      var Gzip = /* @__PURE__ */ (function() {
        function Gzip2(opts, cb) {
          this.c = crc();
          this.l = 0;
          this.v = 1;
          Deflate.call(this, opts, cb);
        }
        Gzip2.prototype.push = function(chunk, final) {
          this.c.p(chunk);
          this.l += chunk.length;
          Deflate.prototype.push.call(this, chunk, final);
        };
        Gzip2.prototype.p = function(c, f) {
          var raw = dopt(c, this.o, this.v && gzhl(this.o), f && 8, this.s);
          if (this.v)
            gzh(raw, this.o), this.v = 0;
          if (f)
            wbytes(raw, raw.length - 8, this.c.d()), wbytes(raw, raw.length - 4, this.l);
          this.ondata(raw, f);
        };
        Gzip2.prototype.flush = function() {
          Deflate.prototype.flush.call(this);
        };
        return Gzip2;
      })();
      exports.Gzip = Gzip;
      exports.Compress = Gzip;
      var AsyncGzip = /* @__PURE__ */ (function() {
        function AsyncGzip2(opts, cb) {
          astrmify([
            bDflt,
            gze,
            function() {
              return [astrm, Deflate, Gzip];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Gzip(ev.data);
            onmessage = astrm(strm);
          }, 8, 1);
        }
        return AsyncGzip2;
      })();
      exports.AsyncGzip = AsyncGzip;
      exports.AsyncCompress = AsyncGzip;
      function gzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt,
          gze,
          function() {
            return [gzipSync];
          }
        ], function(ev) {
          return pbf(gzipSync(ev.data[0], ev.data[1]));
        }, 2, cb);
      }
      exports.gzip = gzip;
      exports.compress = gzip;
      function gzipSync(data, opts) {
        if (!opts)
          opts = {};
        var c = crc(), l = data.length;
        c.p(data);
        var d = dopt(data, opts, gzhl(opts), 8), s = d.length;
        return gzh(d, opts), wbytes(d, s - 8, c.d()), wbytes(d, s - 4, l), d;
      }
      exports.gzipSync = gzipSync;
      exports.compressSync = gzipSync;
      var Gunzip = /* @__PURE__ */ (function() {
        function Gunzip2(opts, cb) {
          this.v = 1;
          this.r = 0;
          Inflate.call(this, opts, cb);
        }
        Gunzip2.prototype.push = function(chunk, final) {
          Inflate.prototype.e.call(this, chunk);
          this.r += chunk.length;
          if (this.v) {
            var p = this.p.subarray(this.v - 1);
            var s = p.length > 3 ? gzs(p) : 4;
            if (s > p.length) {
              if (!final)
                return;
            } else if (this.v > 1 && this.onmember) {
              this.onmember(this.r - p.length);
            }
            this.p = p.subarray(s), this.v = 0;
          }
          Inflate.prototype.c.call(this, final);
          if (this.s.f && !this.s.l && !final) {
            this.v = shft(this.s.p) + 9;
            this.s = { i: 0 };
            this.o = new u8(0);
            this.push(new u8(0), final);
          }
        };
        return Gunzip2;
      })();
      exports.Gunzip = Gunzip;
      var AsyncGunzip = /* @__PURE__ */ (function() {
        function AsyncGunzip2(opts, cb) {
          var _this = this;
          astrmify([
            bInflt,
            guze,
            function() {
              return [astrm, Inflate, Gunzip];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Gunzip(ev.data);
            strm.onmember = function(offset) {
              return postMessage(offset);
            };
            onmessage = astrm(strm);
          }, 9, 0, function(offset) {
            return _this.onmember && _this.onmember(offset);
          });
        }
        return AsyncGunzip2;
      })();
      exports.AsyncGunzip = AsyncGunzip;
      function gunzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt,
          guze,
          function() {
            return [gunzipSync];
          }
        ], function(ev) {
          return pbf(gunzipSync(ev.data[0], ev.data[1]));
        }, 3, cb);
      }
      exports.gunzip = gunzip;
      function gunzipSync(data, opts) {
        var st = gzs(data);
        if (st + 8 > data.length)
          err(6, "invalid gzip data");
        return inflt(data.subarray(st, -8), { i: 2 }, opts && opts.out || new u8(gzl(data)), opts && opts.dictionary);
      }
      exports.gunzipSync = gunzipSync;
      var Zlib = /* @__PURE__ */ (function() {
        function Zlib2(opts, cb) {
          this.c = adler();
          this.v = 1;
          Deflate.call(this, opts, cb);
        }
        Zlib2.prototype.push = function(chunk, final) {
          this.c.p(chunk);
          Deflate.prototype.push.call(this, chunk, final);
        };
        Zlib2.prototype.p = function(c, f) {
          var raw = dopt(c, this.o, this.v && (this.o.dictionary ? 6 : 2), f && 4, this.s);
          if (this.v)
            zlh(raw, this.o), this.v = 0;
          if (f)
            wbytes(raw, raw.length - 4, this.c.d());
          this.ondata(raw, f);
        };
        Zlib2.prototype.flush = function() {
          Deflate.prototype.flush.call(this);
        };
        return Zlib2;
      })();
      exports.Zlib = Zlib;
      var AsyncZlib = /* @__PURE__ */ (function() {
        function AsyncZlib2(opts, cb) {
          astrmify([
            bDflt,
            zle,
            function() {
              return [astrm, Deflate, Zlib];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Zlib(ev.data);
            onmessage = astrm(strm);
          }, 10, 1);
        }
        return AsyncZlib2;
      })();
      exports.AsyncZlib = AsyncZlib;
      function zlib(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bDflt,
          zle,
          function() {
            return [zlibSync];
          }
        ], function(ev) {
          return pbf(zlibSync(ev.data[0], ev.data[1]));
        }, 4, cb);
      }
      exports.zlib = zlib;
      function zlibSync(data, opts) {
        if (!opts)
          opts = {};
        var a = adler();
        a.p(data);
        var d = dopt(data, opts, opts.dictionary ? 6 : 2, 4);
        return zlh(d, opts), wbytes(d, d.length - 4, a.d()), d;
      }
      exports.zlibSync = zlibSync;
      var Unzlib = /* @__PURE__ */ (function() {
        function Unzlib2(opts, cb) {
          Inflate.call(this, opts, cb);
          this.v = opts && opts.dictionary ? 2 : 1;
        }
        Unzlib2.prototype.push = function(chunk, final) {
          Inflate.prototype.e.call(this, chunk);
          if (this.v) {
            if (this.p.length < 6 && !final)
              return;
            this.p = this.p.subarray(zls(this.p, this.v - 1)), this.v = 0;
          }
          if (final) {
            if (this.p.length < 4)
              err(6, "invalid zlib data");
            this.p = this.p.subarray(0, -4);
          }
          Inflate.prototype.c.call(this, final);
        };
        return Unzlib2;
      })();
      exports.Unzlib = Unzlib;
      var AsyncUnzlib = /* @__PURE__ */ (function() {
        function AsyncUnzlib2(opts, cb) {
          astrmify([
            bInflt,
            zule,
            function() {
              return [astrm, Inflate, Unzlib];
            }
          ], this, StrmOpt.call(this, opts, cb), function(ev) {
            var strm = new Unzlib(ev.data);
            onmessage = astrm(strm);
          }, 11, 0);
        }
        return AsyncUnzlib2;
      })();
      exports.AsyncUnzlib = AsyncUnzlib;
      function unzlib(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return cbify(data, opts, [
          bInflt,
          zule,
          function() {
            return [unzlibSync];
          }
        ], function(ev) {
          return pbf(unzlibSync(ev.data[0], gopt(ev.data[1])));
        }, 5, cb);
      }
      exports.unzlib = unzlib;
      function unzlibSync(data, opts) {
        return inflt(data.subarray(zls(data, opts && opts.dictionary), -4), { i: 2 }, opts && opts.out, opts && opts.dictionary);
      }
      exports.unzlibSync = unzlibSync;
      var Decompress = /* @__PURE__ */ (function() {
        function Decompress2(opts, cb) {
          this.o = StrmOpt.call(this, opts, cb) || {};
          this.G = Gunzip;
          this.I = Inflate;
          this.Z = Unzlib;
        }
        Decompress2.prototype.i = function() {
          var _this = this;
          this.s.ondata = function(dat, final) {
            _this.ondata(dat, final);
          };
        };
        Decompress2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (!this.s) {
            if (this.p && this.p.length) {
              var n = new u8(this.p.length + chunk.length);
              n.set(this.p), n.set(chunk, this.p.length);
            } else
              this.p = chunk;
            if (this.p.length > 2) {
              this.s = this.p[0] == 31 && this.p[1] == 139 && this.p[2] == 8 ? new this.G(this.o) : (this.p[0] & 15) != 8 || this.p[0] >> 4 > 7 || (this.p[0] << 8 | this.p[1]) % 31 ? new this.I(this.o) : new this.Z(this.o);
              this.i();
              this.s.push(this.p, final);
              this.p = null;
            }
          } else
            this.s.push(chunk, final);
        };
        return Decompress2;
      })();
      exports.Decompress = Decompress;
      var AsyncDecompress = /* @__PURE__ */ (function() {
        function AsyncDecompress2(opts, cb) {
          Decompress.call(this, opts, cb);
          this.queuedSize = 0;
          this.G = AsyncGunzip;
          this.I = AsyncInflate;
          this.Z = AsyncUnzlib;
        }
        AsyncDecompress2.prototype.i = function() {
          var _this = this;
          this.s.ondata = function(err2, dat, final) {
            _this.ondata(err2, dat, final);
          };
          this.s.ondrain = function(size) {
            _this.queuedSize -= size;
            if (_this.ondrain)
              _this.ondrain(size);
          };
        };
        AsyncDecompress2.prototype.push = function(chunk, final) {
          this.queuedSize += chunk.length;
          Decompress.prototype.push.call(this, chunk, final);
        };
        return AsyncDecompress2;
      })();
      exports.AsyncDecompress = AsyncDecompress;
      function decompress(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        return data[0] == 31 && data[1] == 139 && data[2] == 8 ? gunzip(data, opts, cb) : (data[0] & 15) != 8 || data[0] >> 4 > 7 || (data[0] << 8 | data[1]) % 31 ? inflate(data, opts, cb) : unzlib(data, opts, cb);
      }
      exports.decompress = decompress;
      function decompressSync(data, opts) {
        return data[0] == 31 && data[1] == 139 && data[2] == 8 ? gunzipSync(data, opts) : (data[0] & 15) != 8 || data[0] >> 4 > 7 || (data[0] << 8 | data[1]) % 31 ? inflateSync(data, opts) : unzlibSync(data, opts);
      }
      exports.decompressSync = decompressSync;
      var fltn = function(d, p, t, o) {
        for (var k in d) {
          var val = d[k], n = p + k, op = o;
          if (Array.isArray(val))
            op = mrg(o, val[1]), val = val[0];
          if (val instanceof u8)
            t[n] = [val, op];
          else {
            t[n += "/"] = [new u8(0), op];
            fltn(val, n, t, o);
          }
        }
      };
      var te = typeof TextEncoder != "undefined" && /* @__PURE__ */ new TextEncoder();
      var td = typeof TextDecoder != "undefined" && /* @__PURE__ */ new TextDecoder();
      var tds = 0;
      try {
        td.decode(et, { stream: true });
        tds = 1;
      } catch (e) {
      }
      var dutf8 = function(d) {
        for (var r = "", i2 = 0; ; ) {
          var c = d[i2++];
          var eb = (c > 127) + (c > 223) + (c > 239);
          if (i2 + eb > d.length)
            return { s: r, r: slc(d, i2 - 1) };
          if (!eb)
            r += String.fromCharCode(c);
          else if (eb == 3) {
            c = ((c & 15) << 18 | (d[i2++] & 63) << 12 | (d[i2++] & 63) << 6 | d[i2++] & 63) - 65536, r += String.fromCharCode(55296 | c >> 10, 56320 | c & 1023);
          } else if (eb & 1)
            r += String.fromCharCode((c & 31) << 6 | d[i2++] & 63);
          else
            r += String.fromCharCode((c & 15) << 12 | (d[i2++] & 63) << 6 | d[i2++] & 63);
        }
      };
      var DecodeUTF8 = /* @__PURE__ */ (function() {
        function DecodeUTF82(cb) {
          this.ondata = cb;
          if (tds)
            this.t = new TextDecoder();
          else
            this.p = et;
        }
        DecodeUTF82.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          final = !!final;
          if (this.t) {
            this.ondata(this.t.decode(chunk, { stream: true }), final);
            if (final) {
              if (this.t.decode().length)
                err(8);
              this.t = null;
            }
            return;
          }
          if (!this.p)
            err(4);
          var dat = new u8(this.p.length + chunk.length);
          dat.set(this.p);
          dat.set(chunk, this.p.length);
          var _a2 = dutf8(dat), s = _a2.s, r = _a2.r;
          if (final) {
            if (r.length)
              err(8);
            this.p = null;
          } else
            this.p = r;
          this.ondata(s, final);
        };
        return DecodeUTF82;
      })();
      exports.DecodeUTF8 = DecodeUTF8;
      var EncodeUTF8 = /* @__PURE__ */ (function() {
        function EncodeUTF82(cb) {
          this.ondata = cb;
        }
        EncodeUTF82.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          if (this.d)
            err(4);
          this.ondata(strToU8(chunk), this.d = final || false);
        };
        return EncodeUTF82;
      })();
      exports.EncodeUTF8 = EncodeUTF8;
      function strToU8(str, latin1) {
        if (latin1) {
          var ar_1 = new u8(str.length);
          for (var i2 = 0; i2 < str.length; ++i2)
            ar_1[i2] = str.charCodeAt(i2);
          return ar_1;
        }
        if (te)
          return te.encode(str);
        var l = str.length;
        var ar = new u8(str.length + (str.length >> 1));
        var ai = 0;
        var w = function(v) {
          ar[ai++] = v;
        };
        for (var i2 = 0; i2 < l; ++i2) {
          if (ai + 5 > ar.length) {
            var n = new u8(ai + 8 + (l - i2 << 1));
            n.set(ar);
            ar = n;
          }
          var c = str.charCodeAt(i2);
          if (c < 128 || latin1)
            w(c);
          else if (c < 2048)
            w(192 | c >> 6), w(128 | c & 63);
          else if (c > 55295 && c < 57344)
            c = 65536 + (c & 1023 << 10) | str.charCodeAt(++i2) & 1023, w(240 | c >> 18), w(128 | c >> 12 & 63), w(128 | c >> 6 & 63), w(128 | c & 63);
          else
            w(224 | c >> 12), w(128 | c >> 6 & 63), w(128 | c & 63);
        }
        return slc(ar, 0, ai);
      }
      exports.strToU8 = strToU8;
      function strFromU8(dat, latin1) {
        if (latin1) {
          var r = "";
          for (var i2 = 0; i2 < dat.length; i2 += 16384)
            r += String.fromCharCode.apply(null, dat.subarray(i2, i2 + 16384));
          return r;
        } else if (td) {
          return td.decode(dat);
        } else {
          var _a2 = dutf8(dat), s = _a2.s, r = _a2.r;
          if (r.length)
            err(8);
          return s;
        }
      }
      exports.strFromU8 = strFromU8;
      var dbf = function(l) {
        return l == 1 ? 3 : l < 6 ? 2 : l == 9 ? 1 : 0;
      };
      var slzh = function(d, b) {
        return b + 30 + b2(d, b + 26) + b2(d, b + 28);
      };
      var zh = function(d, b, z) {
        var fnl = b2(d, b + 28), fn = strFromU8(d.subarray(b + 46, b + 46 + fnl), !(b2(d, b + 8) & 2048)), es = b + 46 + fnl, bs = b4(d, b + 20);
        var _a2 = z && bs == 4294967295 ? z64e(d, es) : [bs, b4(d, b + 24), b4(d, b + 42)], sc = _a2[0], su = _a2[1], off = _a2[2];
        return [b2(d, b + 10), sc, su, fn, es + b2(d, b + 30) + b2(d, b + 32), off];
      };
      var z64e = function(d, b) {
        for (; b2(d, b) != 1; b += 4 + b2(d, b + 2))
          ;
        return [b8(d, b + 12), b8(d, b + 4), b8(d, b + 20)];
      };
      var exfl = function(ex) {
        var le = 0;
        if (ex) {
          for (var k in ex) {
            var l = ex[k].length;
            if (l > 65535)
              err(9);
            le += l + 4;
          }
        }
        return le;
      };
      var wzh = function(d, b, f, fn, u, c, ce, co) {
        var fl2 = fn.length, ex = f.extra, col = co && co.length;
        var exl = exfl(ex);
        wbytes(d, b, ce != null ? 33639248 : 67324752), b += 4;
        if (ce != null)
          d[b++] = 20, d[b++] = f.os;
        d[b] = 20, b += 2;
        d[b++] = f.flag << 1 | (c < 0 && 8), d[b++] = u && 8;
        d[b++] = f.compression & 255, d[b++] = f.compression >> 8;
        var dt = new Date(f.mtime == null ? Date.now() : f.mtime), y = dt.getFullYear() - 1980;
        if (y < 0 || y > 119)
          err(10);
        wbytes(d, b, y << 25 | dt.getMonth() + 1 << 21 | dt.getDate() << 16 | dt.getHours() << 11 | dt.getMinutes() << 5 | dt.getSeconds() >> 1), b += 4;
        if (c != -1) {
          wbytes(d, b, f.crc);
          wbytes(d, b + 4, c < 0 ? -c - 2 : c);
          wbytes(d, b + 8, f.size);
        }
        wbytes(d, b + 12, fl2);
        wbytes(d, b + 14, exl), b += 16;
        if (ce != null) {
          wbytes(d, b, col);
          wbytes(d, b + 6, f.attrs);
          wbytes(d, b + 10, ce), b += 14;
        }
        d.set(fn, b);
        b += fl2;
        if (exl) {
          for (var k in ex) {
            var exf = ex[k], l = exf.length;
            wbytes(d, b, +k);
            wbytes(d, b + 2, l);
            d.set(exf, b + 4), b += 4 + l;
          }
        }
        if (col)
          d.set(co, b), b += col;
        return b;
      };
      var wzf = function(o, b, c, d, e) {
        wbytes(o, b, 101010256);
        wbytes(o, b + 8, c);
        wbytes(o, b + 10, c);
        wbytes(o, b + 12, d);
        wbytes(o, b + 16, e);
      };
      var ZipPassThrough = /* @__PURE__ */ (function() {
        function ZipPassThrough2(filename) {
          this.filename = filename;
          this.c = crc();
          this.size = 0;
          this.compression = 0;
        }
        ZipPassThrough2.prototype.process = function(chunk, final) {
          this.ondata(null, chunk, final);
        };
        ZipPassThrough2.prototype.push = function(chunk, final) {
          if (!this.ondata)
            err(5);
          this.c.p(chunk);
          this.size += chunk.length;
          if (final)
            this.crc = this.c.d();
          this.process(chunk, final || false);
        };
        return ZipPassThrough2;
      })();
      exports.ZipPassThrough = ZipPassThrough;
      var ZipDeflate = /* @__PURE__ */ (function() {
        function ZipDeflate2(filename, opts) {
          var _this = this;
          if (!opts)
            opts = {};
          ZipPassThrough.call(this, filename);
          this.d = new Deflate(opts, function(dat, final) {
            _this.ondata(null, dat, final);
          });
          this.compression = 8;
          this.flag = dbf(opts.level);
        }
        ZipDeflate2.prototype.process = function(chunk, final) {
          try {
            this.d.push(chunk, final);
          } catch (e) {
            this.ondata(e, null, final);
          }
        };
        ZipDeflate2.prototype.push = function(chunk, final) {
          ZipPassThrough.prototype.push.call(this, chunk, final);
        };
        return ZipDeflate2;
      })();
      exports.ZipDeflate = ZipDeflate;
      var AsyncZipDeflate = /* @__PURE__ */ (function() {
        function AsyncZipDeflate2(filename, opts) {
          var _this = this;
          if (!opts)
            opts = {};
          ZipPassThrough.call(this, filename);
          this.d = new AsyncDeflate(opts, function(err2, dat, final) {
            _this.ondata(err2, dat, final);
          });
          this.compression = 8;
          this.flag = dbf(opts.level);
          this.terminate = this.d.terminate;
        }
        AsyncZipDeflate2.prototype.process = function(chunk, final) {
          this.d.push(chunk, final);
        };
        AsyncZipDeflate2.prototype.push = function(chunk, final) {
          ZipPassThrough.prototype.push.call(this, chunk, final);
        };
        return AsyncZipDeflate2;
      })();
      exports.AsyncZipDeflate = AsyncZipDeflate;
      var Zip = /* @__PURE__ */ (function() {
        function Zip2(cb) {
          this.ondata = cb;
          this.u = [];
          this.d = 1;
        }
        Zip2.prototype.add = function(file) {
          var _this = this;
          if (!this.ondata)
            err(5);
          if (this.d & 2)
            this.ondata(err(4 + (this.d & 1) * 8, 0, 1), null, false);
          else {
            var f = strToU8(file.filename), fl_1 = f.length;
            var com = file.comment, o = com && strToU8(com);
            var u = fl_1 != file.filename.length || o && com.length != o.length;
            var hl_1 = fl_1 + exfl(file.extra) + 30;
            if (fl_1 > 65535)
              this.ondata(err(11, 0, 1), null, false);
            var header = new u8(hl_1);
            wzh(header, 0, file, f, u, -1);
            var chks_1 = [header];
            var pAll_1 = function() {
              for (var _i = 0, chks_2 = chks_1; _i < chks_2.length; _i++) {
                var chk = chks_2[_i];
                _this.ondata(null, chk, false);
              }
              chks_1 = [];
            };
            var tr_1 = this.d;
            this.d = 0;
            var ind_1 = this.u.length;
            var uf_1 = mrg(file, {
              f,
              u,
              o,
              t: function() {
                if (file.terminate)
                  file.terminate();
              },
              r: function() {
                pAll_1();
                if (tr_1) {
                  var nxt = _this.u[ind_1 + 1];
                  if (nxt)
                    nxt.r();
                  else
                    _this.d = 1;
                }
                tr_1 = 1;
              }
            });
            var cl_1 = 0;
            file.ondata = function(err2, dat, final) {
              if (err2) {
                _this.ondata(err2, dat, final);
                _this.terminate();
              } else {
                cl_1 += dat.length;
                chks_1.push(dat);
                if (final) {
                  var dd = new u8(16);
                  wbytes(dd, 0, 134695760);
                  wbytes(dd, 4, file.crc);
                  wbytes(dd, 8, cl_1);
                  wbytes(dd, 12, file.size);
                  chks_1.push(dd);
                  uf_1.c = cl_1, uf_1.b = hl_1 + cl_1 + 16, uf_1.crc = file.crc, uf_1.size = file.size;
                  if (tr_1)
                    uf_1.r();
                  tr_1 = 1;
                } else if (tr_1)
                  pAll_1();
              }
            };
            this.u.push(uf_1);
          }
        };
        Zip2.prototype.end = function() {
          var _this = this;
          if (this.d & 2) {
            this.ondata(err(4 + (this.d & 1) * 8, 0, 1), null, true);
            return;
          }
          if (this.d)
            this.e();
          else
            this.u.push({
              r: function() {
                if (!(_this.d & 1))
                  return;
                _this.u.splice(-1, 1);
                _this.e();
              },
              t: function() {
              }
            });
          this.d = 3;
        };
        Zip2.prototype.e = function() {
          var bt = 0, l = 0, tl = 0;
          for (var _i = 0, _a2 = this.u; _i < _a2.length; _i++) {
            var f = _a2[_i];
            tl += 46 + f.f.length + exfl(f.extra) + (f.o ? f.o.length : 0);
          }
          var out = new u8(tl + 22);
          for (var _b2 = 0, _c = this.u; _b2 < _c.length; _b2++) {
            var f = _c[_b2];
            wzh(out, bt, f, f.f, f.u, -f.c - 2, l, f.o);
            bt += 46 + f.f.length + exfl(f.extra) + (f.o ? f.o.length : 0), l += f.b;
          }
          wzf(out, bt, this.u.length, tl, l);
          this.ondata(null, out, true);
          this.d = 2;
        };
        Zip2.prototype.terminate = function() {
          for (var _i = 0, _a2 = this.u; _i < _a2.length; _i++) {
            var f = _a2[_i];
            f.t();
          }
          this.d = 2;
        };
        return Zip2;
      })();
      exports.Zip = Zip;
      function zip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        var r = {};
        fltn(data, "", r, opts);
        var k = Object.keys(r);
        var lft = k.length, o = 0, tot = 0;
        var slft = lft, files = new Array(lft);
        var term = [];
        var tAll = function() {
          for (var i3 = 0; i3 < term.length; ++i3)
            term[i3]();
        };
        var cbd = function(a, b) {
          mt(function() {
            cb(a, b);
          });
        };
        mt(function() {
          cbd = cb;
        });
        var cbf = function() {
          var out = new u8(tot + 22), oe = o, cdl = tot - o;
          tot = 0;
          for (var i3 = 0; i3 < slft; ++i3) {
            var f = files[i3];
            try {
              var l = f.c.length;
              wzh(out, tot, f, f.f, f.u, l);
              var badd = 30 + f.f.length + exfl(f.extra);
              var loc = tot + badd;
              out.set(f.c, loc);
              wzh(out, o, f, f.f, f.u, l, tot, f.m), o += 16 + badd + (f.m ? f.m.length : 0), tot = loc + l;
            } catch (e) {
              return cbd(e, null);
            }
          }
          wzf(out, o, files.length, cdl, oe);
          cbd(null, out);
        };
        if (!lft)
          cbf();
        var _loop_1 = function(i3) {
          var fn = k[i3];
          var _a2 = r[fn], file = _a2[0], p = _a2[1];
          var c = crc(), size = file.length;
          c.p(file);
          var f = strToU8(fn), s = f.length;
          var com = p.comment, m = com && strToU8(com), ms = m && m.length;
          var exl = exfl(p.extra);
          var compression = p.level == 0 ? 0 : 8;
          var cbl = function(e, d) {
            if (e) {
              tAll();
              cbd(e, null);
            } else {
              var l = d.length;
              files[i3] = mrg(p, {
                size,
                crc: c.d(),
                c: d,
                f,
                m,
                u: s != fn.length || m && com.length != ms,
                compression
              });
              o += 30 + s + exl + l;
              tot += 76 + 2 * (s + exl) + (ms || 0) + l;
              if (!--lft)
                cbf();
            }
          };
          if (s > 65535)
            cbl(err(11, 0, 1), null);
          if (!compression)
            cbl(null, file);
          else if (size < 16e4) {
            try {
              cbl(null, deflateSync(file, p));
            } catch (e) {
              cbl(e, null);
            }
          } else
            term.push(deflate(file, p, cbl));
        };
        for (var i2 = 0; i2 < slft; ++i2) {
          _loop_1(i2);
        }
        return tAll;
      }
      exports.zip = zip;
      function zipSync(data, opts) {
        if (!opts)
          opts = {};
        var r = {};
        var files = [];
        fltn(data, "", r, opts);
        var o = 0;
        var tot = 0;
        for (var fn in r) {
          var _a2 = r[fn], file = _a2[0], p = _a2[1];
          var compression = p.level == 0 ? 0 : 8;
          var f = strToU8(fn), s = f.length;
          var com = p.comment, m = com && strToU8(com), ms = m && m.length;
          var exl = exfl(p.extra);
          if (s > 65535)
            err(11);
          var d = compression ? deflateSync(file, p) : file, l = d.length;
          var c = crc();
          c.p(file);
          files.push(mrg(p, {
            size: file.length,
            crc: c.d(),
            c: d,
            f,
            m,
            u: s != fn.length || m && com.length != ms,
            o,
            compression
          }));
          o += 30 + s + exl + l;
          tot += 76 + 2 * (s + exl) + (ms || 0) + l;
        }
        var out = new u8(tot + 22), oe = o, cdl = tot - o;
        for (var i2 = 0; i2 < files.length; ++i2) {
          var f = files[i2];
          wzh(out, f.o, f, f.f, f.u, f.c.length);
          var badd = 30 + f.f.length + exfl(f.extra);
          out.set(f.c, f.o + badd);
          wzh(out, o, f, f.f, f.u, f.c.length, f.o, f.m), o += 16 + badd + (f.m ? f.m.length : 0);
        }
        wzf(out, o, files.length, cdl, oe);
        return out;
      }
      exports.zipSync = zipSync;
      var UnzipPassThrough = /* @__PURE__ */ (function() {
        function UnzipPassThrough2() {
        }
        UnzipPassThrough2.prototype.push = function(data, final) {
          this.ondata(null, data, final);
        };
        UnzipPassThrough2.compression = 0;
        return UnzipPassThrough2;
      })();
      exports.UnzipPassThrough = UnzipPassThrough;
      var UnzipInflate = /* @__PURE__ */ (function() {
        function UnzipInflate2() {
          var _this = this;
          this.i = new Inflate(function(dat, final) {
            _this.ondata(null, dat, final);
          });
        }
        UnzipInflate2.prototype.push = function(data, final) {
          try {
            this.i.push(data, final);
          } catch (e) {
            this.ondata(e, null, final);
          }
        };
        UnzipInflate2.compression = 8;
        return UnzipInflate2;
      })();
      exports.UnzipInflate = UnzipInflate;
      var AsyncUnzipInflate = /* @__PURE__ */ (function() {
        function AsyncUnzipInflate2(_, sz) {
          var _this = this;
          if (sz < 32e4) {
            this.i = new Inflate(function(dat, final) {
              _this.ondata(null, dat, final);
            });
          } else {
            this.i = new AsyncInflate(function(err2, dat, final) {
              _this.ondata(err2, dat, final);
            });
            this.terminate = this.i.terminate;
          }
        }
        AsyncUnzipInflate2.prototype.push = function(data, final) {
          if (this.i.terminate)
            data = slc(data, 0);
          this.i.push(data, final);
        };
        AsyncUnzipInflate2.compression = 8;
        return AsyncUnzipInflate2;
      })();
      exports.AsyncUnzipInflate = AsyncUnzipInflate;
      var Unzip = /* @__PURE__ */ (function() {
        function Unzip2(cb) {
          this.onfile = cb;
          this.k = [];
          this.o = {
            0: UnzipPassThrough
          };
          this.p = et;
        }
        Unzip2.prototype.push = function(chunk, final) {
          var _this = this;
          if (!this.onfile)
            err(5);
          if (!this.p)
            err(4);
          if (this.c > 0) {
            var len = Math.min(this.c, chunk.length);
            var toAdd = chunk.subarray(0, len);
            this.c -= len;
            if (this.d)
              this.d.push(toAdd, !this.c);
            else
              this.k[0].push(toAdd);
            chunk = chunk.subarray(len);
            if (chunk.length)
              return this.push(chunk, final);
          } else {
            var f = 0, i2 = 0, is = void 0, buf = void 0;
            if (!this.p.length)
              buf = chunk;
            else if (!chunk.length)
              buf = this.p;
            else {
              buf = new u8(this.p.length + chunk.length);
              buf.set(this.p), buf.set(chunk, this.p.length);
            }
            var l = buf.length, oc = this.c, add = oc && this.d;
            var _loop_2 = function() {
              var _a2;
              var sig = b4(buf, i2);
              if (sig == 67324752) {
                f = 1, is = i2;
                this_1.d = null;
                this_1.c = 0;
                var bf = b2(buf, i2 + 6), cmp_1 = b2(buf, i2 + 8), u = bf & 2048, dd = bf & 8, fnl = b2(buf, i2 + 26), es = b2(buf, i2 + 28);
                if (l > i2 + 30 + fnl + es) {
                  var chks_3 = [];
                  this_1.k.unshift(chks_3);
                  f = 2;
                  var sc_1 = b4(buf, i2 + 18), su_1 = b4(buf, i2 + 22);
                  var fn_1 = strFromU8(buf.subarray(i2 + 30, i2 += 30 + fnl), !u);
                  if (sc_1 == 4294967295) {
                    _a2 = dd ? [-2] : z64e(buf, i2), sc_1 = _a2[0], su_1 = _a2[1];
                  } else if (dd)
                    sc_1 = -1;
                  i2 += es;
                  this_1.c = sc_1;
                  var d_1;
                  var file_1 = {
                    name: fn_1,
                    compression: cmp_1,
                    start: function() {
                      if (!file_1.ondata)
                        err(5);
                      if (!sc_1)
                        file_1.ondata(null, et, true);
                      else {
                        var ctr = _this.o[cmp_1];
                        if (!ctr)
                          file_1.ondata(err(14, "unknown compression type " + cmp_1, 1), null, false);
                        d_1 = sc_1 < 0 ? new ctr(fn_1) : new ctr(fn_1, sc_1, su_1);
                        d_1.ondata = function(err2, dat3, final2) {
                          file_1.ondata(err2, dat3, final2);
                        };
                        for (var _i = 0, chks_4 = chks_3; _i < chks_4.length; _i++) {
                          var dat2 = chks_4[_i];
                          d_1.push(dat2, false);
                        }
                        if (_this.k[0] == chks_3 && _this.c)
                          _this.d = d_1;
                        else
                          d_1.push(et, true);
                      }
                    },
                    terminate: function() {
                      if (d_1 && d_1.terminate)
                        d_1.terminate();
                    }
                  };
                  if (sc_1 >= 0)
                    file_1.size = sc_1, file_1.originalSize = su_1;
                  this_1.onfile(file_1);
                }
                return "break";
              } else if (oc) {
                if (sig == 134695760) {
                  is = i2 += 12 + (oc == -2 && 8), f = 3, this_1.c = 0;
                  return "break";
                } else if (sig == 33639248) {
                  is = i2 -= 4, f = 3, this_1.c = 0;
                  return "break";
                }
              }
            };
            var this_1 = this;
            for (; i2 < l - 4; ++i2) {
              var state_1 = _loop_2();
              if (state_1 === "break")
                break;
            }
            this.p = et;
            if (oc < 0) {
              var dat = f ? buf.subarray(0, is - 12 - (oc == -2 && 8) - (b4(buf, is - 16) == 134695760 && 4)) : buf.subarray(0, i2);
              if (add)
                add.push(dat, !!f);
              else
                this.k[+(f == 2)].push(dat);
            }
            if (f & 2)
              return this.push(buf.subarray(i2), final);
            this.p = buf.subarray(i2);
          }
          if (final) {
            if (this.c)
              err(13);
            this.p = null;
          }
        };
        Unzip2.prototype.register = function(decoder) {
          this.o[decoder.compression] = decoder;
        };
        return Unzip2;
      })();
      exports.Unzip = Unzip;
      var mt = typeof queueMicrotask == "function" ? queueMicrotask : typeof setTimeout == "function" ? setTimeout : function(fn) {
        fn();
      };
      function unzip(data, opts, cb) {
        if (!cb)
          cb = opts, opts = {};
        if (typeof cb != "function")
          err(7);
        var term = [];
        var tAll = function() {
          for (var i3 = 0; i3 < term.length; ++i3)
            term[i3]();
        };
        var files = {};
        var cbd = function(a, b) {
          mt(function() {
            cb(a, b);
          });
        };
        mt(function() {
          cbd = cb;
        });
        var e = data.length - 22;
        for (; b4(data, e) != 101010256; --e) {
          if (!e || data.length - e > 65558) {
            cbd(err(13, 0, 1), null);
            return tAll;
          }
        }
        ;
        var lft = b2(data, e + 8);
        if (lft) {
          var c = lft;
          var o = b4(data, e + 16);
          var z = o == 4294967295 || c == 65535;
          if (z) {
            var ze = b4(data, e - 12);
            z = b4(data, ze) == 101075792;
            if (z) {
              c = lft = b4(data, ze + 32);
              o = b4(data, ze + 48);
            }
          }
          var fltr = opts && opts.filter;
          var _loop_3 = function(i3) {
            var _a2 = zh(data, o, z), c_1 = _a2[0], sc = _a2[1], su = _a2[2], fn = _a2[3], no = _a2[4], off = _a2[5], b = slzh(data, off);
            o = no;
            var cbl = function(e2, d) {
              if (e2) {
                tAll();
                cbd(e2, null);
              } else {
                if (d)
                  files[fn] = d;
                if (!--lft)
                  cbd(null, files);
              }
            };
            if (!fltr || fltr({
              name: fn,
              size: sc,
              originalSize: su,
              compression: c_1
            })) {
              if (!c_1)
                cbl(null, slc(data, b, b + sc));
              else if (c_1 == 8) {
                var infl = data.subarray(b, b + sc);
                if (su < 524288 || sc > 0.8 * su) {
                  try {
                    cbl(null, inflateSync(infl, { out: new u8(su) }));
                  } catch (e2) {
                    cbl(e2, null);
                  }
                } else
                  term.push(inflate(infl, { size: su }, cbl));
              } else
                cbl(err(14, "unknown compression type " + c_1, 1), null);
            } else
              cbl(null, null);
          };
          for (var i2 = 0; i2 < c; ++i2) {
            _loop_3(i2);
          }
        } else
          cbd(null, {});
        return tAll;
      }
      exports.unzip = unzip;
      function unzipSync(data, opts) {
        var files = {};
        var e = data.length - 22;
        for (; b4(data, e) != 101010256; --e) {
          if (!e || data.length - e > 65558)
            err(13);
        }
        ;
        var c = b2(data, e + 8);
        if (!c)
          return {};
        var o = b4(data, e + 16);
        var z = o == 4294967295 || c == 65535;
        if (z) {
          var ze = b4(data, e - 12);
          z = b4(data, ze) == 101075792;
          if (z) {
            c = b4(data, ze + 32);
            o = b4(data, ze + 48);
          }
        }
        var fltr = opts && opts.filter;
        for (var i2 = 0; i2 < c; ++i2) {
          var _a2 = zh(data, o, z), c_2 = _a2[0], sc = _a2[1], su = _a2[2], fn = _a2[3], no = _a2[4], off = _a2[5], b = slzh(data, off);
          o = no;
          if (!fltr || fltr({
            name: fn,
            size: sc,
            originalSize: su,
            compression: c_2
          })) {
            if (!c_2)
              files[fn] = slc(data, b, b + sc);
            else if (c_2 == 8)
              files[fn] = inflateSync(data.subarray(b, b + sc), { out: new u8(su) });
            else
              err(14, "unknown compression type " + c_2);
          }
        }
        return files;
      }
      exports.unzipSync = unzipSync;
    }
  });

  // outputs/MatteLink-0.3.9/src/engine.js
  var require_engine = __commonJS({
    "outputs/MatteLink-0.3.9/src/engine.js"(exports, module) {
      "use strict";
      var { parseExr, decodeExrPart } = require_dist();
      var clamp = (x) => Number.isFinite(x) ? Math.max(0, Math.min(1, x)) : 0;
      function headerText(value) {
        if (typeof value !== "string" || [...value].some((c) => c.charCodeAt(0) > 255)) return value;
        const decoded = new TextDecoder().decode(Uint8Array.from(value, (c) => c.charCodeAt(0)));
        return decoded.includes("\uFFFD") ? value : decoded;
      }
      var tick = () => new Promise((r) => setTimeout(r, 0));
      function hashBits(hex) {
        let n = parseInt(hex, 16) >>> 0;
        const e = n >>> 23 & 255;
        return (e === 0 || e === 255 ? n ^ 1 << 23 : n) >>> 0;
      }
      function color(id) {
        let n = Math.imul(id ^ id >>> 16, 73244475) >>> 0;
        n = Math.imul(n ^ n >>> 16, 73244475) >>> 0;
        return [0.22 + (n & 255) / 340, 0.22 + (n >>> 8 & 255) / 340, 0.22 + (n >>> 16 & 255) / 340];
      }
      function polygonRegion(points, x0, y0, x1, y1) {
        if (points.length < 3 || points.some((p) => !Number.isFinite(p.x) || !Number.isFinite(p.y))) throw Error("\u81EA\u7531\u9009\u533A\u81F3\u5C11\u9700\u8981\u4E09\u4E2A\u6709\u6548\u70B9");
        const width = x1 - x0, out = new Uint8Array(width * (y1 - y0));
        for (let y = y0; y < y1; y++) {
          const scan = y + 0.5, cross = [];
          for (let i = 0, j = points.length - 1; i < points.length; j = i++) {
            const a = points[j], b = points[i];
            if (a.y > scan !== b.y > scan) cross.push(a.x + (scan - a.y) * (b.x - a.x) / (b.y - a.y));
          }
          cross.sort((a, b) => a - b);
          for (let i = 0; i + 1 < cross.length; i += 2) {
            const left = Math.max(x0, Math.ceil(cross[i] - 0.5)), right = Math.min(x1, Math.ceil(cross[i + 1] - 0.5));
            if (right > left) out.fill(1, (y - y0) * width + left - x0, (y - y0) * width + right - x0);
          }
        }
        return out;
      }
      var Scene = class _Scene {
        static async read(buffer) {
          const structure = parseExr(buffer), groups = /* @__PURE__ */ new Map(), indexes = [], metadata = [];
          for (const part of structure.parts) {
            const metas = {};
            for (const [k, v] of Object.entries(part.attributes)) {
              const m = /^cryptomatte\/([^/]+)\/(.+)$/.exec(k);
              if (m) (metas[m[1]] || (metas[m[1]] = {}))[m[2]] = v;
            }
            metadata.push(...Object.values(metas));
          }
          for (const meta of metadata) for (const key of Object.keys(meta)) meta[key] = headerText(meta[key]);
          let geometry = null;
          for (const part of structure.parts) {
            const dw = part.dataWindow, display = part.displayWindow || dw;
            if (!dw || !display) throw Error("EXR \u7F3A\u5C11\u56FE\u50CF\u7A97\u53E3");
            if (part.type && part.type !== "scanlineimage") throw Error("\u7EAF\u63D2\u4EF6\u7248\u6682\u53EA\u652F\u6301 scanline EXR\uFF0C\u8BF7\u8F93\u51FA\u626B\u63CF\u7EBF\u683C\u5F0F");
            const width = display.xMax - display.xMin + 1, height = display.yMax - display.yMin + 1;
            if (!Number.isSafeInteger(width * height) || width <= 0 || height <= 0) throw Error("EXR \u56FE\u50CF\u5C3A\u5BF8\u65E0\u6548");
            if (dw.xMin < display.xMin || dw.yMin < display.yMin || dw.xMax > display.xMax || dw.yMax > display.yMax) throw Error("\u6682\u4E0D\u652F\u6301\u8D85\u51FA displayWindow \u7684 overscan");
            const key = JSON.stringify(display);
            if (geometry && geometry.key !== key) throw Error("\u591A part \u7684 displayWindow \u5FC5\u987B\u4E00\u81F4");
            geometry = { key, width, height, display };
            const metas = {};
            for (const [k, v] of Object.entries(part.attributes)) {
              const m = /^cryptomatte\/([^/]+)\/(.+)$/.exec(k);
              if (m) (metas[m[1]] || (metas[m[1]] = {}))[m[2]] = v;
            }
            metadata.push(...Object.values(metas));
            for (const c of part.channels) {
              const effective = /^[RGBAXrgba]$/.test(c.name) && typeof part.attributes.name === "string" ? part.attributes.name + "." + c.name : c.name;
              const m = /^(.*?)(\d{2,})\.([RGBArgba])$/.exec(effective);
              if (m && (/crypto/i.test(m[1]) || metadata.some((v) => v.name === m[1]))) {
                if (!groups.has(m[1])) groups.set(m[1], /* @__PURE__ */ new Map());
                const ranks = groups.get(m[1]), rank = Number(m[2]);
                if (!ranks.has(rank)) ranks.set(rank, {});
                if (ranks.get(rank)[m[3].toUpperCase()]) throw Error("\u91CD\u590D Cryptomatte rank\uFF1A" + effective);
                ranks.get(rank)[m[3].toUpperCase()] = { part, c };
              } else if (/(^|\.)(IndexOB|IndexMA|ObjectIndex|MaterialIndex)(\.[XxRr])?$/.test(effective)) indexes.push({ name: effective, part, c });
            }
          }
          const passes = [];
          for (const [prefix, ranks] of groups) {
            const meta = metadata.find((m) => m.name === headerText(prefix)) || {}, names = /* @__PURE__ */ new Map();
            if (meta.hash && meta.hash !== "MurmurHash3_32") throw Error("\u4E0D\u652F\u6301\u7684 Cryptomatte hash");
            if (meta.conversion && meta.conversion !== "uint32_to_float32") throw Error("\u4E0D\u652F\u6301\u7684 Cryptomatte conversion");
            if (meta.manifest) for (const [name, hex] of Object.entries(JSON.parse(meta.manifest))) names.set(hashBits(hex), name);
            const pairs = [];
            for (const rank of [...ranks.keys()].sort((a, b) => a - b)) {
              const r = ranks.get(rank);
              if (!"RGBA".split("").every((c) => r[c])) throw Error(prefix + " \u7F3A\u5C11 RGBA rank");
              if ([r.R, r.B].some((v) => [5, 8, 9].includes(v.part.compression))) throw Error("Cryptomatte \u8BF7\u4F7F\u7528\u65E0\u635F ZIP/PIZ/RLE \u538B\u7F29\uFF0C\u5F53\u524D\u6709\u635F\u538B\u7F29\u53EF\u80FD\u7834\u574F ID");
              if (r.R.c.pixelType !== 2 || r.B.c.pixelType !== 2) throw Error("Cryptomatte ID \u5FC5\u987B\u4F7F\u7528 FLOAT32\uFF0C\u4E0D\u80FD\u7528 HALF");
              pairs.push([r.R, r.G], [r.B, r.A]);
            }
            passes.push({ name: headerText(prefix), pairs, names, warning: meta.manif_file && !meta.manifest ? "\u5916\u90E8 manifest \u672A\u5BFC\u5165\uFF0C\u663E\u793A\u6570\u5B57 ID\uFF1B\u8986\u76D6\u7387\u4E0D\u53D7\u5F71\u54CD" : "" });
          }
          for (const index of indexes) passes.push({ name: index.name, index, names: /* @__PURE__ */ new Map(), warning: "\u666E\u901A Index \u901A\u9053\u6CA1\u6709\u539F\u59CB\u6297\u952F\u9F7F\u8986\u76D6\u7387\uFF0C\u8BF7\u4F18\u5148\u4F7F\u7528 Cryptomatte" });
          if (!passes.length) throw Error("\u6CA1\u6709\u627E\u5230 Cryptomatte / IndexOB / IndexMA \u901A\u9053");
          const s = new _Scene();
          Object.assign(s, { buffer, structure, passes, ...geometry });
          await s.activate(0);
          return s;
        }
        async activate(index) {
          if (!Number.isInteger(index) || !this.passes[index]) throw Error("\u901A\u9053\u65E0\u6548");
          const p = this.passes[index], decoded = /* @__PURE__ */ new Map(), n = this.width * this.height;
          const get = (ref) => {
            if (!decoded.has(ref.part.id)) {
              decoded.set(ref.part.id, decodeExrPart(this.buffer, this.structure, { partId: ref.part.id }));
            }
            const c = decoded.get(ref.part.id).channels[ref.c.name];
            if (c.xSampling !== 1 || c.ySampling !== 1) throw Error("ID \u901A\u9053\u4E0D\u652F\u6301\u5B50\u91C7\u6837");
            const d = ref.part.dataWindow, sw = d.xMax - d.xMin + 1, sh = d.yMax - d.yMin + 1;
            if (c.data.length !== sw * sh) throw Error("EXR \u901A\u9053\u5C3A\u5BF8\u4E0D\u5339\u914D");
            if (sw === this.width && sh === this.height && d.xMin === this.display.xMin && d.yMin === this.display.yMin) return c.data;
            const data = new Float32Array(n), ox = d.xMin - this.display.xMin, oy = d.yMin - this.display.yMin;
            for (let y = 0; y < sh; y++) data.set(c.data.subarray(y * sw, (y + 1) * sw), (y + oy) * this.width + ox);
            return data;
          };
          const ids = [], weights = [];
          if (p.index) {
            const data = get(p.index), id = new Uint32Array(n), w = new Float32Array(n);
            for (let i = 0; i < n; i++) {
              id[i] = Math.max(0, Math.round(data[i])) >>> 0;
              w[i] = id[i] ? 1 : 0;
            }
            ids.push(id);
            weights.push(w);
          } else for (const [a, b] of p.pairs) {
            await tick();
            const raw = get(a), w = get(b);
            for (let i = 0; i < n; i++) w[i] = clamp(w[i]);
            ids.push(new Uint32Array(raw.buffer, raw.byteOffset, raw.length));
            weights.push(w);
          }
          Object.assign(this, { index, p, ids, weights, selected: /* @__PURE__ */ new Map(), cache: /* @__PURE__ */ new Map(), undo: [] });
        }
        coverage(id) {
          const out = new Float32Array(this.width * this.height);
          for (let r = 0; r < this.ids.length; r++) {
            const ids = this.ids[r], w = this.weights[r];
            for (let i = 0; i < out.length; i++) if (ids[i] === id) out[i] += w[i];
          }
          for (let i = 0; i < out.length; i++) out[i] = clamp(out[i]);
          return out;
        }
        components(id) {
          if (this.cache.has(id)) return this.cache.get(id);
          const cov = this.coverage(id), labels = new Int32Array(cov.length), queue = new Int32Array(cov.length);
          let count = 0;
          for (let i = 0; i < cov.length; i++) if (cov[i] > 0 && !labels[i]) {
            count++;
            let head = 0, tail = 1;
            queue[0] = i;
            labels[i] = count;
            while (head < tail) {
              const k = queue[head++], x = k % this.width, y = Math.floor(k / this.width);
              for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
                const xx = x + dx, yy = y + dy;
                if (xx < 0 || yy < 0 || xx >= this.width || yy >= this.height) continue;
                const q = yy * this.width + xx;
                if (cov[q] > 0 && !labels[q]) {
                  labels[q] = count;
                  queue[tail++] = q;
                }
              }
            }
          }
          const result = { cov, labels, count };
          this.cache.set(id, result);
          while (this.cache.size > 2) this.cache.delete(this.cache.keys().next().value);
          return result;
        }
        snapshot() {
          this.undo.push(new Map([...this.selected].map(([k, v]) => [k, new Set(v)])));
          if (this.undo.length > 20) this.undo.shift();
        }
        async pick(rect, { mode = "replace", connected = false, contain = false, threshold = 0, point = false, polygon = null } = {}) {
          if (!["replace", "add", "subtract"].includes(mode) || !Number.isFinite(threshold) || threshold < 0 || threshold > 1) throw Error("\u9009\u62E9\u53C2\u6570\u65E0\u6548");
          let [x0, y0, x1, y1] = rect.map(Math.floor);
          [x0, x1] = [x0, x1].sort((a, b) => a - b).map((x) => Math.max(0, Math.min(this.width, x)));
          [y0, y1] = [y0, y1].sort((a, b) => a - b).map((y) => Math.max(0, Math.min(this.height, y)));
          if (x1 <= x0 || y1 <= y0) return;
          const region = polygon ? polygonRegion(polygon, x0, y0, x1, y1) : null;
          const inside = (x, y) => x >= x0 && x < x1 && y >= y0 && y < y1 && (!region || region[(y - y0) * (x1 - x0) + x - x0] !== 0);
          const candidates = /* @__PURE__ */ new Map();
          for (let r = 0; r < this.ids.length; r++) for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
            if (!inside(x, y)) continue;
            const i = y * this.width + x, id = this.ids[r][i], weight = this.weights[r][i];
            if (id && weight > threshold) candidates.set(id, (candidates.get(id) || 0) + weight);
          }
          if (point && candidates.size) {
            let best = 0, total = -1;
            for (const id of candidates.keys()) {
              let value = 0;
              for (let r = 0; r < this.ids.length; r++) if (this.ids[r][y0 * this.width + x0] === id) value += this.weights[r][y0 * this.width + x0];
              if (value > total) {
                best = id;
                total = value;
              }
            }
            candidates.clear();
            candidates.set(best, total);
          }
          if (candidates.size > 4096) throw Error("\u5355\u6B21\u6700\u591A\u9009\u62E9 4096 \u4E2A ID");
          const hits = /* @__PURE__ */ new Map();
          for (const id of candidates.keys()) {
            await tick();
            const { cov, labels, count } = this.components(id), touched = /* @__PURE__ */ new Set(), outside = /* @__PURE__ */ new Set();
            for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
              const i = y * this.width + x;
              if (inside(x, y) && cov[i] > threshold) touched.add(labels[i]);
            }
            touched.delete(0);
            if (contain && !point) for (let i = 0; i < labels.length; i++) {
              const x = i % this.width, y = Math.floor(i / this.width);
              if (labels[i] && !inside(x, y)) outside.add(labels[i]);
            }
            const chosen = connected ? touched : new Set(Array.from({ length: count }, (_, i) => i + 1));
            if (contain && !point) {
              if (connected) {
                for (const c of outside) chosen.delete(c);
              } else if (outside.size) chosen.clear();
            }
            if (chosen.size) hits.set(id, chosen);
          }
          this.snapshot();
          if (mode === "replace") this.selected = hits;
          else for (const [id, labels] of hits) {
            const old = this.selected.get(id) || /* @__PURE__ */ new Set();
            for (const c of labels) {
              if (mode === "add") old.add(c);
              else old.delete(c);
            }
            if (old.size) this.selected.set(id, old);
            else this.selected.delete(id);
          }
        }
        matte() {
          const out = new Float32Array(this.width * this.height);
          for (const [id, chosen] of this.selected) {
            const { cov, labels } = this.components(id);
            for (let i = 0; i < out.length; i++) if (chosen.has(labels[i])) out[i] += cov[i];
          }
          for (let i = 0; i < out.length; i++) out[i] = clamp(out[i]);
          return out;
        }
        rgb() {
          const n = this.width * this.height, out = new Float32Array(n * 3), colors = /* @__PURE__ */ new Map();
          for (let r = 0; r < this.ids.length; r++) {
            const ids = this.ids[r], w = this.weights[r];
            for (let i = 0; i < n; i++) if (ids[i] && w[i]) {
              let c = colors.get(ids[i]);
              if (!c) {
                c = color(ids[i]);
                colors.set(ids[i], c);
              }
              for (let k = 0; k < 3; k++) out[i * 3 + k] += c[k] * w[i];
            }
          }
          for (let i = 0; i < out.length; i++) out[i] = clamp(out[i]);
          return out;
        }
        preview(view = "ids", matte = null, region = null) {
          const left = region ? Math.max(0, Math.min(this.width - 1, Math.floor(region.left))) : 0, top = region ? Math.max(0, Math.min(this.height - 1, Math.floor(region.top))) : 0;
          const right = region ? Math.max(left + 1, Math.min(this.width, Math.ceil(region.right))) : this.width, bottom = region ? Math.max(top + 1, Math.min(this.height, Math.ceil(region.bottom))) : this.height;
          const ratio = region ? Math.max(1e-3, Math.min(1, region.ratio)) : Math.min(1, 1600 / Math.max(this.width, this.height)), width = Math.max(1, Math.ceil((right - left) * ratio)), height = Math.max(1, Math.ceil((bottom - top) * ratio));
          const data = new Uint8Array(width * height * 3), m = matte || this.matte(), colors = /* @__PURE__ */ new Map();
          for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
            const i = Math.min(this.height - 1, top + Math.floor(y * (bottom - top) / height)) * this.width + Math.min(this.width - 1, left + Math.floor(x * (right - left) / width)), o = (y * width + x) * 3;
            if (view === "ids" && m[i] > 0) {
              data[o] = data[o + 1] = data[o + 2] = 255;
              continue;
            }
            if (view === "matte") {
              data[o] = data[o + 1] = data[o + 2] = Math.round(m[i] * 255);
              continue;
            }
            const rgb = [0, 0, 0];
            for (let r = 0; r < this.ids.length; r++) {
              const id = this.ids[r][i], w = this.weights[r][i];
              if (id && w) {
                let c = colors.get(id);
                if (!c) {
                  c = color(id);
                  colors.set(id, c);
                }
                for (let k = 0; k < 3; k++) rgb[k] += c[k] * w;
              }
            }
            const factor = 1;
            for (let k = 0; k < 3; k++) data[o + k] = Math.round(clamp(rgb[k]) * factor * 255);
          }
          return { data, width, height, left, top, right, bottom };
        }
        info() {
          return { width: this.width, height: this.height, origin: [this.display.xMin, this.display.yMin], active: this.index, passes: this.passes.map((p) => p.name), warning: this.p.warning, selected: [...this.selected].map(([id, c]) => ({ id: id.toString(16).padStart(8, "0"), name: this.p.names.get(id) || "ID " + id.toString(16).padStart(8, "0"), components: c.size })) };
        }
      };
      module.exports = { Scene, hashBits, color };
      var { zlibSync } = require_browser2();
      function png16(pixels, width, height) {
        const raw = new Uint8Array((width * 2 + 1) * height), dv = new DataView(raw.buffer);
        for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) dv.setUint16(y * (width * 2 + 1) + 1 + x * 2, Math.round(clamp(pixels[y * width + x]) * 65535), false);
        const table = new Uint32Array(256);
        for (let i = 0; i < 256; i++) {
          let c = i;
          for (let j = 0; j < 8; j++) c = c & 1 ? 3988292384 ^ c >>> 1 : c >>> 1;
          table[i] = c >>> 0;
        }
        function chunk(name, data) {
          const out2 = new Uint8Array(data.length + 12), v = new DataView(out2.buffer);
          v.setUint32(0, data.length);
          for (let i = 0; i < 4; i++) out2[i + 4] = name.charCodeAt(i);
          out2.set(data, 8);
          let c = 4294967295;
          for (let i = 4; i < out2.length - 4; i++) c = table[(c ^ out2[i]) & 255] ^ c >>> 8;
          v.setUint32(out2.length - 4, (c ^ 4294967295) >>> 0);
          return out2;
        }
        const header = new Uint8Array(13), h = new DataView(header.buffer);
        h.setUint32(0, width);
        h.setUint32(4, height);
        header[8] = 16;
        const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", header), chunk("IDAT", zlibSync(raw)), chunk("IEND", new Uint8Array())];
        const out = new Uint8Array(parts.reduce((a, p) => a + p.length, 0));
        let offset = 0;
        for (const p of parts) {
          out.set(p, offset);
          offset += p.length;
        }
        return out;
      }
      module.exports.png16 = png16;
      function pngRGB(pixels, width, height) {
        const raw = new Uint8Array((width * 3 + 1) * height);
        for (let y = 0; y < height; y++) raw.set(pixels.subarray(y * width * 3, (y + 1) * width * 3), y * (width * 3 + 1) + 1);
        const table = new Uint32Array(256);
        for (let i = 0; i < 256; i++) {
          let c = i;
          for (let j = 0; j < 8; j++) c = c & 1 ? 3988292384 ^ c >>> 1 : c >>> 1;
          table[i] = c >>> 0;
        }
        function chunk(name, data) {
          const out2 = new Uint8Array(data.length + 12), v = new DataView(out2.buffer);
          v.setUint32(0, data.length);
          for (let i = 0; i < 4; i++) out2[i + 4] = name.charCodeAt(i);
          out2.set(data, 8);
          let c = 4294967295;
          for (let i = 4; i < out2.length - 4; i++) c = table[(c ^ out2[i]) & 255] ^ c >>> 8;
          v.setUint32(out2.length - 4, (c ^ 4294967295) >>> 0);
          return out2;
        }
        const header = new Uint8Array(13), h = new DataView(header.buffer);
        h.setUint32(0, width);
        h.setUint32(4, height);
        header[8] = 8;
        header[9] = 2;
        const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", header), chunk("IDAT", zlibSync(raw, { level: 1 })), chunk("IEND", new Uint8Array())];
        const out = new Uint8Array(parts.reduce((a, p) => a + p.length, 0));
        let offset = 0;
        for (const p of parts) {
          out.set(p, offset);
          offset += p.length;
        }
        return out;
      }
      module.exports.pngRGB = pngRGB;
    }
  });

  // outputs/MatteLink-0.3.9/src/index.js
  var require_index = __commonJS({
    "outputs/MatteLink-0.3.9/src/index.js"(exports, module) {
      require_utf8();
      module.exports = require_engine();
    }
  });
  return require_index();
})();
