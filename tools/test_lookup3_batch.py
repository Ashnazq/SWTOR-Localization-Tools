import random
import unittest
from ftsig import hashlittle2
from lookup3_batch import hash_many


class BatchHashTests(unittest.TestCase):
    def test_boundary_lengths_and_random_bytes_match_scalar(self):
        rng=random.Random(29)
        paths=[bytes(rng.randrange(256) for _ in range(n)) for n in [0,1,2,3,4,11,12,13,23,24,25,64,255]*10]
        self.assertEqual(hash_many(paths),[hashlittle2(p) for p in paths])
        self.assertEqual(hash_many([]),[])


if __name__=='__main__':unittest.main()
