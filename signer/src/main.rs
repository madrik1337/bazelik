//! Fetches provisioning profiles from Apple with an Apple ID, for a free or a paid team, without a Mac.
//!
//!     bazelik-signer --state DIR --out DIR (--serial HEX | --new-p12 FILE) --app BUNDLE_ID[,APP_GROUP]...
//!                       [--app ...]... [--team ID] [--udid UDID]
//!
//! The Apple ID and its password are asked on the terminal every time and never stored. The state directory holds the
//! made-up machine identity that Apple's login wants to see again next time and, after --new-p12, the key it made.
//! With --serial the profiles are for a certificate that exists: no certificate is created or revoked. --new-p12 asks
//! Apple for a new certificate and writes it with its key, under the password "bazelik"; revoking an older one
//! needs the user's explicit choice.

use isideload::{
    anisette::remote_v3::RemoteV3AnisetteProvider,
    auth::apple_account::{AppleAccount, TwoFactorCallbackParams, TwoFactorCallbackResponse},
    dev::{
        app_groups::AppGroupsApi,
        app_ids::{AppId, AppIdsApi},
        certificates::{CertificatesApi, DevelopmentCertificate},
        developer_session::DeveloperSession,
        device_type::DeveloperDeviceType,
        devices::DevicesApi,
        teams::TeamsApi,
    },
    sideload::{builder::MaxCertsBehavior, cert_identity::CertificateIdentity},
    util::fs_storage::FsStorage,
};
use rootcause::prelude::*;
use std::{
    io::Write,
    path::{Path, PathBuf},
};

#[derive(Default)]
struct Options {
    state: PathBuf,
    out: PathBuf,
    /// Bundle id and app groups.
    apps: Vec<(String, Vec<String>)>,
    team: Option<String>,
    serial: Option<String>,
    new_p12: Option<PathBuf>,
    udid: Option<String>,
}

fn parse(arguments: impl Iterator<Item = String>) -> Result<Options, String> {
    let mut options = Options::default();
    let mut arguments = arguments;
    while let Some(name) = arguments.next() {
        let mut value = || arguments.next().ok_or(format!("{name} needs a value"));
        match name.as_str() {
            "--state" => options.state = value()?.into(),
            "--out" => options.out = value()?.into(),
            "--app" => {
                let value = value()?;
                let mut parts = value.split(',').map(String::from);
                let bundle_id = parts.next().filter(|id| !id.is_empty() && !id.contains('/'));
                options.apps.push((bundle_id.ok_or("--app needs a bundle id")?, parts.collect()));
            }
            "--team" => options.team = Some(value()?),
            "--serial" => options.serial = Some(value()?),
            "--new-p12" => options.new_p12 = Some(value()?.into()),
            "--udid" => options.udid = Some(value()?),
            _ => return Err(format!("unknown argument {name}")),
        }
    }
    if options.apps.is_empty() || options.state.as_os_str().is_empty() || options.out.as_os_str().is_empty() {
        return Err("--app, --state and --out are required".to_string());
    }
    if options.serial.is_some() == options.new_p12.is_some() {
        return Err("give either --serial or --new-p12".to_string());
    }
    Ok(options)
}

/// Serial numbers are written with and without leading zeros, in both cases.
fn same_serial(a: &str, b: &str) -> bool {
    a.trim_start_matches('0').eq_ignore_ascii_case(b.trim_start_matches('0'))
}

fn ask(question: &str) -> Result<String, Report> {
    print!("{question}");
    std::io::stdout().flush()?;
    let mut answer = String::new();
    if std::io::stdin().read_line(&mut answer)? == 0 {
        bail!("no answer: run this in a terminal");
    }
    Ok(answer.trim().to_string())
}

fn write_private(path: &Path, data: &[u8]) -> Result<(), Report> {
    use std::os::unix::fs::OpenOptionsExt;
    let mut file = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(path)?;
    file.write_all(data)?;
    Ok(())
}

async fn two_factor(params: TwoFactorCallbackParams) -> Result<TwoFactorCallbackResponse, Report> {
    if params.unknown {
        println!("That way of getting a code did not work.");
    } else if params.sms {
        println!("Apple sent a code by SMS.");
    } else {
        println!("Apple sent a code to your devices.");
    }
    for number in &params.numbers {
        println!("  p{} = send an SMS to {}", number.id, number.number_with_dial_code);
    }
    println!("  d = send to your devices, r = send again");
    loop {
        let answer = ask("Code: ")?;
        return Ok(match answer.as_str() {
            "" => continue,
            "d" => TwoFactorCallbackResponse::SendToDevices,
            "r" if !params.unknown => TwoFactorCallbackResponse::ResendCode,
            other => match other.strip_prefix('p').and_then(|id| id.parse().ok()) {
                Some(id) => TwoFactorCallbackResponse::SendSms(id),
                None => TwoFactorCallbackResponse::SubmitCode(other.to_string()),
            },
        });
    }
}

fn describe(certificate: &DevelopmentCertificate) -> String {
    format!(
        "{} on {} (serial {})",
        certificate.name.as_deref().unwrap_or("unnamed"),
        certificate.machine_name.as_deref().unwrap_or("an unknown computer"),
        certificate.serial_number.as_deref().unwrap_or("?")
    )
}

async fn choose_revoked(certificates: Vec<DevelopmentCertificate>) -> Result<Option<Vec<String>>, Report> {
    println!("Apple allows no more certificates. Revoking one stops every app signed with it, on any computer:");
    for (index, certificate) in certificates.iter().enumerate() {
        println!("  {} = {}", index + 1, describe(certificate));
    }
    let answer = ask("Number to revoke, or Enter to stop: ")?;
    let chosen = answer.parse::<usize>().ok().and_then(|n| certificates.get(n.wrapping_sub(1)));
    Ok(chosen.and_then(|c| c.serial_number.clone()).map(|serial| vec![serial]))
}

async fn run(options: Options) -> Result<(), Report> {
    std::fs::create_dir_all(&options.state)?;
    println!("Signing in to Apple directly. The third-party server ani.iloader.app only makes up the computer Apple's");
    println!("login expects to see: it gets neither the Apple ID nor the password.");
    let apple_id = ask("Apple ID: ")?;
    let password = rpassword::prompt_password("Password (not shown, not stored): ")?;
    let anisette = RemoteV3AnisetteProvider::default_provider()?
        .set_storage(Box::new(FsStorage::new(options.state.clone())))
        .set_serial_number("2".to_string());
    let mut account = AppleAccount::builder(&apple_id).anisette_provider(anisette).login(&password, two_factor).await?;
    drop(password);
    let mut session = DeveloperSession::from_account(&mut account).await?;

    let mut teams = session.list_teams().await?;
    if let Some(wanted) = &options.team {
        teams.retain(|team| &team.team_id == wanted);
    }
    let team = match teams.len() {
        0 => bail!("this Apple ID has no such team"),
        1 => teams.remove(0),
        _ => {
            for (index, team) in teams.iter().enumerate() {
                println!("  {} = {} ({})", index + 1, team.name.as_deref().unwrap_or("unnamed"), team.team_id);
            }
            let number: usize = ask("Team: ")?.parse()?;
            if number == 0 || number > teams.len() {
                bail!("no such team");
            }
            teams.remove(number - 1)
        }
    };
    println!("team {}", team.team_id);

    if let Some(udid) = &options.udid {
        session.ensure_device_registered(&team, "iPhone", udid, DeveloperDeviceType::Ios).await?;
    }
    if let Some(serial) = &options.serial {
        let certificates = session.list_ios_certs(&team).await?;
        let known = |c: &&DevelopmentCertificate| c.serial_number.as_deref().is_some_and(|s| same_serial(s, serial));
        match certificates.iter().find(known) {
            Some(certificate) => println!("certificate {}", describe(certificate)),
            None => bail!("Apple no longer lists certificate {serial} in team {}: revoked or expired", team.team_id),
        }
    }
    if let Some(file) = &options.new_p12 {
        let behavior = MaxCertsBehavior::Prompt(choose_revoked);
        let storage = FsStorage::new(options.state.clone());
        let identity =
            CertificateIdentity::retrieve("bazelik", &apple_id, &mut session, &team, &storage, &behavior).await?;
        write_private(file, &identity.as_p12("bazelik").await?)?;
        println!("certificate {}", identity.get_serial_number());
    }

    std::fs::create_dir_all(&options.out)?;
    for (bundle_id, groups) in &options.apps {
        let known: Option<AppId> =
            session.list_app_ids(&team, None).await?.app_ids.into_iter().find(|id| &id.identifier == bundle_id);
        let mut app = match known {
            Some(app) => app,
            None => {
                println!("registering {bundle_id} (a free account may register 10 identifiers in 7 days)");
                session.add_app_id(&team, "bazelik", bundle_id, None).await?
            }
        };
        for group in groups {
            app.ensure_group_feature(&mut session, &team).await?;
            let group = session.ensure_app_group(&team, "bazelik", group, None).await?;
            session.assign_app_group(&team, &group, &app, None).await?;
        }
        let profile = session.download_team_provisioning_profile(&team, &app, None).await?;
        write_private(&options.out.join(format!("{bundle_id}.mobileprovision")), profile.encoded_profile.as_ref())?;
    }
    Ok(())
}

#[tokio::main]
async fn main() {
    let options = parse(std::env::args().skip(1)).unwrap_or_else(|error| {
        eprintln!("bazelik-signer: {error}");
        std::process::exit(2);
    });
    rustls::crypto::ring::default_provider().install_default().expect("no other provider is installed yet");
    if let Err(error) = run(options).await {
        eprintln!("bazelik-signer: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arguments(text: &str) -> Result<Options, String> {
        parse(text.split_whitespace().map(String::from))
    }

    #[test]
    fn arguments_are_checked() {
        let options = arguments("--state s --out o --serial 1 --app a,g,h --app b").ok().unwrap();
        assert_eq!(options.apps[0], ("a".to_string(), vec!["g".to_string(), "h".to_string()]));
        assert_eq!(options.apps[1], ("b".to_string(), vec![]));
        for wrong in [
            "--app a --state s --out o",
            "--app a --state s --out o --serial 1 --new-p12 f",
            "--app a --state s --serial 1",
            "--app ../a --state s --out o --serial 1",
            "--password x",
        ] {
            assert!(arguments(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn serials_compare_as_numbers() {
        assert!(same_serial("00AB12", "ab12"));
        assert!(!same_serial("AB12", "AB120"));
    }
}
