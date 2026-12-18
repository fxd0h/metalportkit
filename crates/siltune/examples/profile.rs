fn main() {
    match siltune::Profile::current() {
        Some(p) => println!("{p}\nfast cores {} efficiency {}", p.fast_cores(), p.efficiency_cores()),
        None => println!("could not read the machine profile"),
    }
}
