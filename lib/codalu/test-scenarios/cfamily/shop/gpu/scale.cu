#include "scale.cuh"

struct job {
  __device__ static void run(float &x, const char *note) { x = twice(x); }  // "on the device"
};

__global__ void scale(float *values, int n) {
  if (threadIdx.x < n) job::run(values[threadIdx.x], "method of this file");
}

void scale_all(float *values, int n, cudaStream_t stream) {
  scale<<<1, 64, 0, stream>>>(values, n);  // "launch"
}
