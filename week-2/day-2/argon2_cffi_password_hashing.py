from time import perf_counter

from argon2 import PasswordHasher, exceptions

ph = PasswordHasher(time_cost=3)
ph2 = PasswordHasher(time_cost=12)

password = "HELLOWORLD"
start1 = perf_counter()
hash1 = ph.hash(password)
stop1 = perf_counter()
start2 = perf_counter()
hash2 = ph2.hash(password)
stop2 = perf_counter()

print("Is h1 = h2?", hash1 == hash2)
print(hash1)
print("time for h1 = ", stop1 - start1)
print(hash2)
print("time for h2 = ", stop2 - start2)
try:
    print('Is h1 = hash("HELLOWORLD" + {same_salt})?', ph.verify(hash1, "HELLOWORLD"))
except exceptions.VerifyMismatchError:
    print("ERROR: HASH MISMATCH")

try:
    print('Is h1 = hash("helloworld" + {same_salt})?', ph.verify(hash2, "helloworld"))
except exceptions.VerifyMismatchError:
    print('Is unhash(h1) = "helloworld"? False')

print("END")
