#pragma once
#include <cuda_runtime.h>

/// Multiply a value by two.
__device__ __forceinline__ float twice(float x) { return 2 * x; }
/// Multiply `n` values by two.
__global__ void scale(float *values, int n);
