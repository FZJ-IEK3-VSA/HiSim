//! MINPACK's `lmdif` for one parameter and one residual, as SciPy 1.17's C translation of MINPACK runs it.
//!
//! `hplib.fit_p_th_ref` calls `scipy.optimize.leastsq(fit_func_p_th_ref, [1000], args=...)` with its defaults. That is
//! `lmdif` with `m = n = 1`, `ftol = xtol = 1.49012e-8`, `gtol = 0`, `maxfev = 400`, `epsfcn = 0` and `factor = 100`;
//! `fdjac2` takes one forward difference, and `qrfac`, `lmpar`, `qrsolv` and `enorm` collapse to the scalar
//! operations below. The order of every operation, including the sums that start at zero and the C `fmax`/`fmin`'s
//! NaN behaviour, is the order of SciPy's `__minpack.c`. A closed-form root would stop elsewhere and give other bits.

/// The machine epsilon of an IEEE binary64, MINPACK's `dpmpar[0]`.
const EPSMCH: f64 = f64::EPSILON;
/// The smallest positive normal binary64, MINPACK's `dpmpar[1]`.
const DWARF: f64 = f64::MIN_POSITIVE;
/// SciPy's default relative tolerance of the sum of squares and of two consecutive iterates.
const FTOL: f64 = 1.49012e-8;
/// SciPy's default relative tolerance of two consecutive iterates (`xtol`).
const XTOL: f64 = 1.49012e-8;
/// SciPy's default orthogonality tolerance (`gtol`), zero.
const GTOL: f64 = 0.0;
/// `200 * (n + 1)` function evaluations allowed for `n = 1` without an analytic Jacobian.
const MAXFEV: i32 = 400;
/// SciPy's initial step bound as a multiple of the scaled starting point.
const FACTOR: f64 = 100.0;

/// MINPACK's `fmax`: the non-NaN argument, otherwise the greater one.
fn c_fmax(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        return b;
    }
    if b.is_nan() || a >= b {
        return a;
    }
    b
}

/// MINPACK's `fmin`: the non-NaN argument, otherwise the lesser one.
fn c_fmin(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        return b;
    }
    if b.is_nan() || a <= b {
        return a;
    }
    b
}

/// C's `pow(value, 2.0)` as the compiler emits it at the optimisation level of SciPy's wheel.
fn square(value: f64) -> f64 {
    value * value
}

/// `enorm` of a one-element vector, with MINPACK's small, intermediate and large sums and its order of operations.
fn enorm(value: f64) -> f64 {
    let rgiant = 2.0_f64.powf(63.5);
    let rdwarf = 0.5 / rgiant;
    let agiant = rgiant;
    let mut s1 = 0.0;
    let mut s2 = 0.0;
    let mut s3 = 0.0;
    let mut x1max = 0.0;
    let mut x3max = 0.0;
    let xabs = value.abs();
    if xabs <= rdwarf || xabs >= agiant {
        if xabs > rdwarf {
            if xabs > x1max {
                s1 = 1.0 + s1 * square(x1max / xabs);
                x1max = xabs;
            } else {
                s1 += square(xabs / x1max);
            }
        } else if xabs > x3max {
            s3 = 1.0 + s3 * square(x3max / xabs);
            x3max = xabs;
        } else if xabs != 0.0 {
            s3 += square(xabs / x3max);
        }
    } else {
        s2 += xabs * xabs;
    }
    if s1 != 0.0 {
        return x1max * (s1 + (s2 / x1max) / x1max).sqrt();
    }
    if s2 != 0.0 {
        if s2 >= x3max {
            return (s2 * (1.0 + (x3max / s2) * (x3max * s3))).sqrt();
        }
        return (x3max * ((s2 / x3max) + (x3max * s3))).sqrt();
    }
    x3max * s3.sqrt()
}

/// The scalar result of `qrfac`: the Householder vector's one component, `rdiag` and the column's norm.
#[derive(Debug, Clone, Copy)]
struct Qr1 {
    /// `fjac[0]` after the Householder transformation.
    fjac: f64,
    /// `rdiag[0]`, the signed diagonal of the one-by-one R.
    rdiag: f64,
    /// `acnorm[0]`, the norm of the Jacobian's one column.
    acnorm: f64,
}

/// The state of `lmdif` for one parameter and one residual.
struct Lmdif1<F> {
    /// The residual function `fit_func_p_th_ref`.
    residual: F,
    /// `x[0]`, the parameter MINPACK improves.
    x: f64,
    /// `fvec[0]`, the residual at `x`.
    fvec: f64,
    /// `fnorm`, `enorm(fvec)`.
    fnorm: f64,
    /// `diag[0]`, the scale of the parameter.
    diag: f64,
    /// `qtf[0]`, the first component of `Q^T fvec`.
    qtf: f64,
    /// `delta`, the trust-region bound.
    delta: f64,
    /// `par`, the Levenberg-Marquardt parameter.
    par: f64,
    /// `xnorm`, the norm of the scaled iterate.
    xnorm: f64,
    /// `gnorm`, the norm of the scaled gradient.
    gnorm: f64,
    /// The outer iteration number, starting at one.
    iter: i32,
    /// The number of residual evaluations.
    nfev: i32,
    /// MINPACK's termination code; zero while the iteration runs.
    info: i32,
}

impl<F: Fn(f64) -> f64> Lmdif1<F> {
    /// `lmdif`'s initialization: evaluate the residual at `[1000]` and set its counters to MINPACK's values.
    fn new(residual: F) -> Self {
        let x = 1000.0;
        let fvec = residual(x);
        Self {
            residual,
            x,
            fvec,
            fnorm: enorm(fvec),
            diag: 0.0,
            qtf: 0.0,
            delta: 0.0,
            par: 0.0,
            xnorm: 0.0,
            gnorm: 0.0,
            iter: 1,
            nfev: 1,
            info: 0,
        }
    }

    /// Run the outer and inner loops and return the last `x`, whatever MINPACK's termination code is.
    #[allow(clippy::neg_cmp_op_on_partial_ord)] // C's `while (ratio < 1e-4)` is false for a NaN ratio; `>=` is not its inverse.
    fn run(&mut self) -> f64 {
        'outer: loop {
            let qr = self.qr_of_jacobian();
            let (r, qtf) = self.form_qtf(&qr);
            self.qtf = qtf;
            self.gnorm = self.gradient(r, qr.acnorm);
            if self.gnorm <= GTOL {
                self.info = 4;
                break 'outer;
            }
            if self.iter == 1 {
                self.scale_first_iteration(qr.acnorm);
            }
            self.diag = c_fmax(self.diag, qr.acnorm);
            loop {
                let ratio = self.inner_step(r);
                if self.info != 0 {
                    break 'outer;
                }
                if !(ratio < 0.0001) {
                    break;
                }
            }
        }
        self.x
    }

    /// `fdjac2` and `qrfac`: one forward-difference evaluation and the QR of the one-by-one Jacobian.
    fn qr_of_jacobian(&mut self) -> Qr1 {
        let jac = self.fdjac2();
        self.nfev += 1;
        Self::qrfac(jac)
    }

    /// `fdjac2`'s forward difference, with `eps = sqrt(fmax(epsfcn, epsmch))` and `epsfcn = 0`.
    fn fdjac2(&mut self) -> f64 {
        let eps = EPSMCH.sqrt();
        let temp = self.x;
        let mut h = eps * temp.abs();
        if h == 0.0 {
            h = eps;
        }
        self.x = temp + h;
        let residual_at_h = (self.residual)(self.x);
        self.x = temp;
        (residual_at_h - self.fvec) / h
    }

    /// `qrfac(m=1, n=1, pivot=1)`: the Householder transformation of the one Jacobian element.
    fn qrfac(jac: f64) -> Qr1 {
        let mut fjac = jac;
        let acnorm = enorm(jac);
        let mut ajnorm = enorm(jac);
        let rdiag = if ajnorm == 0.0 {
            -ajnorm
        } else {
            if fjac < 0.0 {
                ajnorm = -ajnorm;
            }
            fjac /= ajnorm;
            fjac += 1.0;
            -ajnorm
        };
        Qr1 { fjac, rdiag, acnorm }
    }

    /// Form `(Q^T fvec)[0]` and replace the Householder vector's diagonal by `rdiag[0]`.
    fn form_qtf(&self, qr: &Qr1) -> (f64, f64) {
        let mut wa4 = self.fvec;
        if qr.fjac != 0.0 {
            let mut ssum = 0.0;
            ssum += qr.fjac * wa4;
            let temp = -ssum / qr.fjac;
            wa4 += qr.fjac * temp;
        }
        (qr.rdiag, wa4)
    }

    /// The norm of the scaled gradient, `gnorm`.
    fn gradient(&self, r: f64, acnorm: f64) -> f64 {
        let mut gnorm = 0.0;
        if self.fnorm != 0.0 && acnorm != 0.0 {
            let mut ssum = 0.0;
            ssum += r * (self.qtf / self.fnorm);
            gnorm = c_fmax(gnorm, (ssum / acnorm).abs());
        }
        gnorm
    }

    /// The first outer iteration's scaling of `x` and its initial step bound `delta`.
    fn scale_first_iteration(&mut self, acnorm: f64) {
        self.diag = acnorm;
        if acnorm == 0.0 {
            self.diag = 1.0;
        }
        self.xnorm = enorm(self.diag * self.x);
        self.delta = FACTOR * self.xnorm;
        if self.delta == 0.0 {
            self.delta = FACTOR;
        }
    }

    /// One inner iteration: `lmpar`, the trial point, the reductions, the step bound and the convergence tests.
    fn inner_step(&mut self, r: f64) -> f64 {
        let direction = self.lmpar(r);
        let p = -direction;
        let x_plus_p = self.x + p;
        let pnorm = enorm(self.diag * p);
        if self.iter == 1 {
            self.delta = c_fmin(self.delta, pnorm);
        }
        let fvec1 = (self.residual)(x_plus_p);
        self.nfev += 1;
        let fnorm1 = enorm(fvec1);
        let actred = if 0.1 * fnorm1 < self.fnorm { 1.0 - square(fnorm1 / self.fnorm) } else { -1.0 };
        let temp1 = enorm(r * p) / self.fnorm;
        let temp2 = (self.par.sqrt() * pnorm) / self.fnorm;
        let prered = temp1 * temp1 + temp2 * temp2 / 0.5;
        let dirder = -(temp1 * temp1 + temp2 * temp2);
        let ratio = if prered != 0.0 { actred / prered } else { 0.0 };
        self.update_step_bound(ratio, actred, fnorm1, pnorm, dirder);
        if ratio >= 0.0001 {
            self.accept_iterate(x_plus_p, fvec1, fnorm1);
        }
        self.test_convergence(actred, prered, ratio);
        ratio
    }

    /// Update `delta` and `par` from the ratio of actual to predicted reduction.
    fn update_step_bound(&mut self, ratio: f64, actred: f64, fnorm1: f64, pnorm: f64, dirder: f64) {
        if ratio <= 0.25 {
            let mut temp = if actred < 0.0 { (0.5 * dirder) / (dirder + 0.5 * actred) } else { 0.5 };
            if 0.1 * fnorm1 >= self.fnorm || temp < 0.1 {
                temp = 0.1;
            }
            self.delta = temp * c_fmin(self.delta, pnorm / 0.1);
            self.par /= temp;
        } else if self.par == 0.0 || ratio >= 0.75 {
            self.delta = pnorm / 0.5;
            self.par *= 0.5;
        }
    }

    /// A successful iteration: keep `x + p`, its residual and the norm of its scaled value.
    fn accept_iterate(&mut self, x_plus_p: f64, fvec1: f64, fnorm1: f64) {
        self.x = x_plus_p;
        self.xnorm = enorm(self.diag * self.x);
        self.fvec = fvec1;
        self.fnorm = fnorm1;
        self.iter += 1;
    }

    /// MINPACK's convergence tests, in their order, including the stringent tolerances after `maxfev`.
    fn test_convergence(&mut self, actred: f64, prered: f64, ratio: f64) {
        if actred.abs() <= FTOL && prered <= FTOL && 0.5 * ratio <= 1.0 {
            self.info = 1;
        }
        if self.delta <= XTOL * self.xnorm {
            self.info = 2;
        }
        if actred.abs() <= FTOL && prered <= FTOL && 0.5 * ratio <= 1.0 && self.info == 2 {
            self.info = 3;
        }
        if self.info != 0 {
            return;
        }
        if self.nfev >= MAXFEV {
            self.info = 5;
        }
        if actred.abs() <= EPSMCH && prered <= EPSMCH && 0.5 * ratio <= 1.0 {
            self.info = 6;
        }
        if self.delta <= EPSMCH * self.xnorm {
            self.info = 7;
        }
        if self.gnorm <= EPSMCH {
            self.info = 8;
        }
    }

    /// `lmpar` for one parameter: return the least-squares direction and update `par`.
    fn lmpar(&mut self, r: f64) -> f64 {
        let qtb = self.qtf;
        let mut nsing = 1;
        let mut wa1 = qtb;
        if r == 0.0 && nsing == 1 {
            nsing = 0;
        }
        if nsing < 1 {
            wa1 = 0.0;
        }
        if nsing > 0 {
            wa1 /= r;
        }
        let mut x = wa1;
        let mut wa2 = self.diag * x;
        let mut dxnorm = enorm(wa2);
        let mut fp = dxnorm - self.delta;
        if fp <= 0.1 * self.delta {
            self.par = 0.0;
            return x;
        }
        let mut parl = 0.0;
        if nsing == 1 {
            wa1 = self.diag * (wa2 / dxnorm);
            wa1 = (wa1 - 0.0) / r;
            let temp = enorm(wa1);
            parl = ((fp / self.delta) / temp) / temp;
        }
        let ssum = r * qtb;
        wa1 = ssum / self.diag;
        let gnorm = enorm(wa1);
        let mut paru = gnorm / self.delta;
        if paru == 0.0 {
            paru = DWARF / c_fmin(self.delta, 0.1);
        }
        self.par = c_fmin(c_fmax(self.par, parl), paru);
        if self.par == 0.0 {
            self.par = gnorm / dxnorm;
        }
        let mut iter = 0;
        loop {
            iter += 1;
            if self.par == 0.0 {
                self.par = c_fmax(DWARF, paru * 0.001);
            }
            let (new_x, sdiag) = Self::qrsolv(r, self.par.sqrt() * self.diag, qtb);
            x = new_x;
            wa2 = self.diag * x;
            dxnorm = enorm(wa2);
            let previous_fp = fp;
            fp = dxnorm - self.delta;
            if fp.abs() <= 0.1 * self.delta || (parl == 0.0 && fp <= previous_fp && previous_fp < 0.0) || iter == 10 {
                return x;
            }
            wa1 = self.diag * (wa2 / dxnorm);
            wa1 /= sdiag;
            let temp = enorm(wa1);
            let parc = ((fp / self.delta) / temp) / temp;
            if fp > 0.0 {
                parl = c_fmax(parl, self.par);
            }
            if fp < 0.0 {
                paru = c_fmin(paru, self.par);
            }
            self.par = c_fmax(parl, self.par + parc);
        }
    }

    /// `qrsolv` for one row of the diagonal matrix: return the solution and the diagonal of S.
    fn qrsolv(r_in: f64, diag: f64, qtb: f64) -> (f64, f64) {
        let mut r = r_in;
        let mut wa = qtb;
        let mut sdiag;
        if diag != 0.0 {
            sdiag = diag;
            if sdiag != 0.0 {
                let (ccos, ssin) = if r.abs() < sdiag.abs() {
                    let ccotan = r / sdiag;
                    let ssin = 0.5 / (0.25 + 0.25 * square(ccotan)).sqrt();
                    (ssin * ccotan, ssin)
                } else {
                    let ttan = sdiag / r;
                    let ccos = 0.5 / (0.25 + 0.25 * square(ttan)).sqrt();
                    (ccos, ccos * ttan)
                };
                r *= ccos;
                r += ssin * sdiag;
                wa *= ccos;
            }
        }
        sdiag = r;
        let mut nsing = 1;
        if sdiag == 0.0 && nsing == 1 {
            nsing = 0;
        }
        if nsing < 1 {
            wa = 0.0;
        }
        if nsing > 0 {
            wa = (wa - 0.0) / sdiag;
        }
        (wa, sdiag)
    }
}

/// `scipy.optimize.leastsq` for one parameter: fit `residual(x)` to zero from `x = 1000`.
pub fn lmdif(residual: impl Fn(f64) -> f64) -> f64 {
    Lmdif1::new(residual).run()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A linear residual: MINPACK's Gauss-Newton step reaches the root from the starting point.
    #[test]
    fn a_linear_residual_reaches_the_root() {
        let fitted = lmdif(|x| 2.0 * x - 10000.0);
        assert_eq!(fitted, 5000.0);
    }

    /// A NaN residual makes `fmax` report a zero gradient and leaves the starting point, as hplib's group 3 needs.
    #[test]
    fn a_nan_residual_leaves_the_starting_point() {
        assert_eq!(lmdif(|_x| f64::NAN), 1000.0);
    }

    /// `enorm` of one number is MINPACK's scaled square root, not a plain absolute value.
    #[test]
    fn enorm_of_one_number_keeps_minpacks_scaling() {
        assert_eq!(enorm(0.0), 0.0);
        assert_eq!(enorm(-3.0), 3.0);
        assert!(enorm(f64::NAN).is_nan());
    }
}
