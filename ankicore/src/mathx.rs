//! f32 math for no_std. libm is used on the host too, so host tests see the
//! same numbers as the reader. Inherent methods (when core has them) win.
pub(crate) trait F32Ext {
    fn powf(self, n: f32) -> f32;
    fn exp(self) -> f32;
    fn ln(self) -> f32;
    fn round(self) -> f32;
    fn floor(self) -> f32;
    fn ceil(self) -> f32;
    fn sqrt(self) -> f32;
    fn mul_add(self, a: f32, b: f32) -> f32;
    fn powi(self, n: i32) -> f32;
}

impl F32Ext for f32 {
    fn powf(self, n: f32) -> f32 { libm::powf(self, n) }
    fn exp(self) -> f32 { libm::expf(self) }
    fn ln(self) -> f32 { libm::logf(self) }
    fn round(self) -> f32 { libm::roundf(self) }
    fn floor(self) -> f32 { libm::floorf(self) }
    fn ceil(self) -> f32 { libm::ceilf(self) }
    fn sqrt(self) -> f32 { libm::sqrtf(self) }
    fn mul_add(self, a: f32, b: f32) -> f32 { libm::fmaf(self, a, b) }
    fn powi(self, n: i32) -> f32 {
        let mut r = 1.0f32;
        for _ in 0..n.unsigned_abs() { r *= self; }
        if n < 0 { 1.0 / r } else { r }
    }
}
