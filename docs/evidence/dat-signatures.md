# DAT 尾部 RSA 签名

对象：`52PLUSE113.dat`（ID-52A/E PLUS 1.13，SHA-256 `6003a147bdc8fc95c595b34febfe57e8b36a5ea663e89ef9429e242f375060bc`）与 `50J105.dat`（ID-50 日本版 1.05，SHA-256 `6fdc9f7c3c0b2e972664d205fa97ffc5bd47ec2fb44e3321a06a9ea108f91956`）。只验证这两个样本。

## 结论

两个 DAT 的末尾都是 **RSA-2048 + SHA-256** 签名，签名编码为 PKCS#1 v1.5：

```
m = signature ^ 65537 mod n
m == 00 01 FF ... FF 00 || DigestInfo(SHA-256) || SHA-256(signed_data)
DigestInfo = 30 31 30 0d 06 09 60 86 48 01 65 03 04 02 01 05 00 04 20
```

公钥不单独放在容器头部，而是以 **512 个 ASCII 十六进制字符**存放在 `component1` 中，后跟 NUL 和 6 位十六进制指数 `010001`（即 65537）：

| 样本 | component1 偏移 | 模数（大写十六进制，256 字节） |
|---|---:|---|
| `52PLUSE113.dat` | `0x48bf` | `B4B068C2F1550274BBB2C4C003CDC481485F67D3689E16F9DCA35E2483742A41AA19CCC9AF83A330E24D3510F2F9A4AFAA9D4DDB4B47ABDE45FF1B110C1CBBB804AC741A7D9CBCAE5E1ABF933A35E35430494ED148CF2A9FCE0119F027A495D2C5C67B4F9630C050F81C558ED2FD7989F43ECEC792D19A6D4EC4265544B470ED51C6737032EA1473D9068702906E75B3A360D74D46E1E44C218728158A1F9736030490889B5AEBEBA3C86C1DA8B4B7495D0DFD137264AABE59B0F9340F94E859AC69D13DC912B3DA67772FC9159B2FB7AE1BA43BE155493856C33504C8AFEED03F341368AD5F2B2EEED31493BDA9740C892C9964D3AE164D76FC55F2C4FABC25` |
| `50J105.dat` | `0x4861` | `AD0D667874CE2C847835D4F02F8454A14C4ACB969D53A9B6EEDF2502A75E561D23B458756BDE21FED379F623F76BCB5ED2E73715DD776E08024E6884F72D226792DE46AB849032B3343F2F40B64EE660B8047BF9D9C1A615A6014F85DA1B0CEE17ED11E66E00ED7B45C8388E5BCC52B44257588AC84414D449B4211A409C68CC2C2E357F31029A301222F6042D0131F13C4A62BCAB47D427A3B504A992355B60F32F6D09017FFC038B84A1E65446AD2E34AC4133EDDF15FEB48D9C1118668F6A737C93293FC722ADAFD2F09810F7C59A3DF62B99FD52A8CA54589E1071CA93B8E0C8C301745A580523A566DC16ABB02F7BE4858D96C8169075B91B78E22BE25F` |

指数均为 `e = 0x010001 = 65537`。

## 容器布局与签名覆盖范围

### 52PLUSE113.dat

```
0x00  0x5c                 头部（magic、7 个版本字段、4 组长度）
0x5c  ...                  4 × (存储流 + 16 字节 MD5)
EOF-258 .. EOF-256        2 字节机型 trailer 38 67（DX3867）
EOF-256 .. EOF            256 字节全局 RSA 签名
```

实际字节范围：

- 全局签名的被签名数据是 `raw[:len(raw) - 256]`，即包含头部、四个存储流、四个 MD5 以及 `38 67` trailer；
- 签名字段是文件最后 256 字节；
- 被签名数据的 SHA-256：`239e0fdd3ea068f9e8623db4a8ab35957892f183eccb5b99c7ff182c912fa131`。

### 50J105.dat

原先按“每段后 0x100/0x200 附加区 + 末尾 2 字节 `49 7d`”记录。实际布局是：

```
0x00  0x24                 头部（magic、2 个版本字段、2 组长度）
0x24  ...                  component1 存储流
...                        component1 的 256 字节 RSA 签名
...                        component2 存储流
...                        component2 的 256 字节 RSA 签名
EOF-258                   2 字节机型 trailer 43 89（DX4389）
EOF-256                  全局 256 字节 RSA 签名
```

因此：

- 每个组件的 256 字节签名只覆盖**该组件自身的存储流**，不含头部、其它组件或 trailer；
- 末尾 256 字节另有一个**全局签名**，覆盖 `raw[:len(raw) - 256]`，包含头部、两段存储流、两个组件签名和 `43 89` trailer；
- `49 7d` 只是末尾全局 RSA 签名最后两个字节，不是机型 trailer。`43 89` 对应 `component1` 中的 `DX4389` 字符串。

| 签名 | 被签名数据范围 | SHA-256 |
|---|---|---|
| component1 | `[0x24, 0x14fb3b)` | `788f8af1f8915d6ed50fe65fee74111d59eecd1e8b458238a2e3dbb806af876b` |
| component2 | `[0x14fc3b, 0x15d522)` | `aa2a38ed5d24002ba07e22d9b5a1f0465073aa151d8c510ca453c2f83f9881d7` |
| global | `[0x0, 0x15d624)` | `11d4f7be25b9b0689523c321786a8c0a258309ac0c21bc362412e226a23a28d2` |

## 固件侧证据

- `component1` 中公钥字符串被主程序校验代码引用。ID-50 的通用校验辅助函数 `FUN_ffe921f5`（`0xFFE921F5`）接受模数字符串和指数字符串，解析出 256 字节 RSA 公钥后，以 `md_alg=6`（SHA-256）、`hash_len=0x20`、`sig_len=0x100` 调用 mbedTLS 的公钥验签路径（`0xFFF4C406`）。
- ID-50 的 `FUN_ffe79ee7`（`0xFFE79EE7`）与 `FUN_ffe7a31e`（`0xFFE7A31E`）分别读取主控、DSP 的存储流并做 SHA-256，然后在流末尾读取 256 字节签名调用 `FUN_ffe921f5`。
- ID-50 的 `FUN_ffe7973e`（`0xFFE7973E`）遍历组件后回到文件开头，以 `file_size - 0x100` 为数据长度调用 `FUN_ffe7961a`（`0xFFE7961A`），最后读取文件末尾 256 字节作为全局签名。
- ID-52 PLUS 的主程序在 `0xFFE8FBF9` 附近使用同一组 ASCII 模数/指数字符串；实际覆盖范围由上述 RSA 解密和 SHA-256 比对确定。

## 复现

```sh
uv run --locked python -m tools.analysis.probe_dat_signatures
uv run --locked python -m unittest tests.tools.id52.test_dat_signatures tests.tools.id52.test_id50_unpack
```

探针会读取两个原厂 DAT，打印公钥来源、每个签名的被签名数据范围、SHA-256 和验证结果。

## 限制

样本只包含公钥，没有私钥；已能验证原厂签名，但不能为修改后的 DAT 生成新签名。`id52 pack` 仍不处理带全局签名的 Plus 或 ID-50 容器。
