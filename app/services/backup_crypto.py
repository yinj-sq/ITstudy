# -*- coding: utf-8 -*-
"""管理端备份 ZIP 可选加密（AES-256-GCM + PBKDF2-HMAC-SHA256）。

文件格式：MAGIC(22 字节) || salt(16) || nonce(12) || ciphertext || tag(16)
"""
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b'ITSTUDY-BACKUP-ENC-v1\n'
SALT_LEN = 16
NONCE_LEN = 12
TAG_LEN = 16
KDF_ITERATIONS = 200_000
_CHUNK = 1024 * 1024


def _derive_key(password, salt):
    if isinstance(password, str):
        password = password.encode('utf-8')
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return kdf.derive(password)


def encrypt_file(src_path, dst_path, password):
    """把 src_path 流式加密写入 dst_path，返回 dst_path。"""
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(password, salt)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    with open(src_path, 'rb') as fin, open(dst_path, 'wb') as fout:
        fout.write(MAGIC)
        fout.write(salt)
        fout.write(nonce)
        for chunk in iter(lambda: fin.read(_CHUNK), b''):
            fout.write(encryptor.update(chunk))
        fout.write(encryptor.finalize())
        fout.write(encryptor.tag)
    return dst_path


def decrypt_file(src_path, dst_path, password):
    """流式解密并校验认证标签；口令错误/文件损坏抛异常且不残留输出。"""
    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        raise ValueError('输出路径不能与输入加密文件相同')
    with open(src_path, 'rb') as fin:
        if fin.read(len(MAGIC)) != MAGIC:
            raise ValueError('不是 ITstudy 加密备份文件（文件头不匹配）')
        salt = fin.read(SALT_LEN)
        nonce = fin.read(NONCE_LEN)
        if len(salt) != SALT_LEN or len(nonce) != NONCE_LEN:
            raise ValueError('加密备份文件头不完整')
        data_start = fin.tell()
        fin.seek(0, os.SEEK_END)
        total_size = fin.tell()
        ct_len = total_size - data_start - TAG_LEN
        if ct_len < 0:
            raise ValueError('加密备份文件不完整')
        fin.seek(total_size - TAG_LEN)
        tag = fin.read(TAG_LEN)
        fin.seek(data_start)
        key = _derive_key(password, salt)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        try:
            with open(dst_path, 'wb') as fout:
                remaining = ct_len
                while remaining > 0:
                    chunk = fin.read(min(_CHUNK, remaining))
                    if not chunk:
                        raise ValueError('加密备份文件损坏')
                    remaining -= len(chunk)
                    fout.write(decryptor.update(chunk))
                fout.write(decryptor.finalize())
        except Exception:
            try:
                os.remove(dst_path)
            except OSError:
                pass
            raise
    return dst_path
